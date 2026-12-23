"""In-process background jobs with state and checkpoints in the case database.

A job handler receives a :class:`JobContext`, opens its own connection, and commits its
checkpoint in the same transaction as each batch of work, so a restart can resume from
the last committed batch.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from forai import audit
from forai.audit import Actor
from forai.cases import CaseRef, CaseStore
from forai.db import tx
from forai.errors import Conflict, NotFound
from forai.util import canonical_json, utc_now

log = logging.getLogger("forai.jobs")


class JobCancelled(Exception):
    pass


class JobInterrupted(Exception):
    """The application is shutting down; the job can be resumed later."""


@dataclass
class JobContext:
    store: CaseStore
    case: CaseRef
    job_id: int
    kind: str
    params: dict[str, Any]
    actor: Actor
    checkpoint: dict[str, Any]
    current: int = 0
    total: int = 0
    message: str = ""
    _cancel: threading.Event = field(default_factory=threading.Event)
    _shutdown: threading.Event = field(default_factory=threading.Event)

    def check(self) -> None:
        """Raise if cancellation or shutdown was requested. Call between batches."""
        if self._cancel.is_set():
            raise JobCancelled()
        if self._shutdown.is_set():
            raise JobInterrupted()

    def set_progress(self, current: int | None = None, total: int | None = None,
                     message: str | None = None) -> None:
        if current is not None:
            self.current = current
        if total is not None:
            self.total = total
        if message is not None:
            self.message = message

    def save(self, conn: Any, checkpoint: dict[str, Any] | None = None) -> None:
        """Persist progress (and optionally a checkpoint) on the caller's transaction."""
        if checkpoint is not None:
            self.checkpoint = checkpoint
        conn.execute(
            "UPDATE jobs SET progress_current = ?, progress_total = ?, message = ?,"
            " checkpoint_json = ? WHERE id = ?",
            (self.current, self.total, self.message, canonical_json(self.checkpoint), self.job_id),
        )


Handler = Callable[[JobContext], None]


class JobManager:
    def __init__(self, store: CaseStore, max_workers: int = 2):
        self.store = store
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="forai-job")
        self._handlers: dict[str, Handler] = {}
        self._active: dict[tuple[str, int], JobContext] = {}
        self._futures: dict[tuple[str, int], Future[None]] = {}
        self._lock = threading.Lock()

    def register(self, kind: str, handler: Handler) -> None:
        self._handlers[kind] = handler

    # ---- submission -----------------------------------------------------------------

    def _exclusive_clash(self, case_uuid: str, key: str | None) -> bool:
        if not key:
            return False
        return any(cu == case_uuid and ctx.params.get("_exclusive") == key
                   for (cu, _), ctx in self._active.items())

    def submit(self, case: CaseRef, kind: str, params: dict[str, Any], actor: Actor, *,
               exclusive: str | None = None) -> int:
        if kind not in self._handlers:
            raise NotFound(f"unknown job kind {kind!r}")
        params = {**params, "_exclusive": exclusive} if exclusive else dict(params)
        with self._lock:
            if self._exclusive_clash(case.case_uuid, exclusive):
                raise Conflict("an equivalent job is already running for this case")
            with self.store.open_db(case) as conn, tx(conn):
                cur = conn.execute(
                    "INSERT INTO jobs (kind, status, params_json, created_at, created_by)"
                    " VALUES (?, 'queued', ?, ?, ?)",
                    (kind, canonical_json(params), utc_now(), actor.id),
                )
                job_id = int(cur.lastrowid)
                audit.append(conn, case.case_uuid, actor, "job.submitted", object_type="job",
                             object_id=job_id, payload={"kind": kind, "params": params})
            self._start(case, job_id, kind, params, actor, {})
        return job_id

    def resume(self, case: CaseRef, job_id: int, actor: Actor) -> int:
        with self._lock:
            if (case.case_uuid, job_id) in self._active:
                raise Conflict("job is already running")
            with self.store.open_db(case) as conn:
                row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    raise NotFound("job not found")
                if row["status"] not in ("interrupted", "failed", "cancelled"):
                    raise Conflict(f"a job with status {row['status']!r} cannot be resumed")
                params = json.loads(row["params_json"])
                if self._exclusive_clash(case.case_uuid, params.get("_exclusive")):
                    raise Conflict("an equivalent job is already running for this case")
                with tx(conn):
                    conn.execute("UPDATE jobs SET status = 'queued', error = '',"
                                 " cancel_requested = 0, finished_at = NULL WHERE id = ?", (job_id,))
                    audit.append(conn, case.case_uuid, actor, "job.resumed", object_type="job",
                                 object_id=job_id, payload={"kind": row["kind"]})
            self._start(case, job_id, row["kind"], params, actor, json.loads(row["checkpoint_json"]))
        return job_id

    def _start(self, case: CaseRef, job_id: int, kind: str, params: dict[str, Any], actor: Actor,
               checkpoint: dict[str, Any]) -> None:
        ctx = JobContext(self.store, case, job_id, kind, params, actor, checkpoint)
        key = (case.case_uuid, job_id)
        self._active[key] = ctx
        self._futures[key] = self._pool.submit(self._run, ctx)

    # ---- execution ------------------------------------------------------------------

    def _run(self, ctx: JobContext) -> None:
        status, error = "complete", ""
        try:
            with self.store.open_db(ctx.case) as conn, tx(conn):
                conn.execute("UPDATE jobs SET status = 'running', started_at = ? WHERE id = ?",
                             (utc_now(), ctx.job_id))
            ctx.check()
            self._handlers[ctx.kind](ctx)
        except JobCancelled:
            status = "cancelled"
        except JobInterrupted:
            status = "interrupted"
        except Exception as exc:  # noqa: BLE001 - recorded on the job and in the audit log
            log.exception("job %s (%s) failed", ctx.job_id, ctx.kind)
            status, error = "failed", f"{type(exc).__name__}: {exc}"
        try:
            with self.store.open_db(ctx.case) as conn, tx(conn):
                conn.execute(
                    "UPDATE jobs SET status = ?, error = ?, finished_at = ?, progress_current = ?,"
                    " progress_total = ?, message = ? WHERE id = ?",
                    (status, error, utc_now(), ctx.current, ctx.total, ctx.message, ctx.job_id),
                )
                audit.append(conn, ctx.case.case_uuid, ctx.actor, "job.finished", object_type="job",
                             object_id=ctx.job_id,
                             payload={"kind": ctx.kind, "status": status, "error": error})
        except Exception:  # noqa: BLE001
            log.exception("could not record final state of job %s", ctx.job_id)
        finally:
            with self._lock:
                self._active.pop((ctx.case.case_uuid, ctx.job_id), None)

    # ---- control and inspection -----------------------------------------------------

    def cancel(self, case: CaseRef, job_id: int, actor: Actor) -> None:
        with self._lock:
            ctx = self._active.get((case.case_uuid, job_id))
        if ctx is None:
            raise Conflict("job is not running")
        ctx._cancel.set()
        with self.store.open_db(case) as conn, tx(conn):
            conn.execute("UPDATE jobs SET cancel_requested = 1 WHERE id = ?", (job_id,))
            audit.append(conn, case.case_uuid, actor, "job.cancel_requested", object_type="job",
                         object_id=job_id)

    def has_active(self, case_uuid: str) -> bool:
        with self._lock:
            return any(cu == case_uuid for cu, _ in self._active)

    def active_summary(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{"case_uuid": cu, "job_id": jid, "kind": ctx.kind, "current": ctx.current,
                     "total": ctx.total, "message": ctx.message}
                    for (cu, jid), ctx in self._active.items()]

    def list(self, case: CaseRef, limit: int = 100) -> list[dict[str, Any]]:
        with self.store.open_db(case) as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]
        with self._lock:
            live = {jid: ctx for (cu, jid), ctx in self._active.items() if cu == case.case_uuid}
        for row in rows:
            row["params"] = json.loads(row.pop("params_json"))
            row["checkpoint"] = json.loads(row.pop("checkpoint_json"))
            ctx = live.get(row["id"])
            row["active"] = ctx is not None
            if ctx is not None:
                row.update(progress_current=ctx.current, progress_total=ctx.total,
                           message=ctx.message)
        return rows

    def wait(self, case_uuid: str, job_id: int, timeout: float | None = None) -> None:
        future = self._futures.get((case_uuid, job_id))
        if future is not None:
            future.result(timeout=timeout)

    def recover(self) -> int:
        """Mark jobs left 'queued' or 'running' by a previous process as interrupted."""
        recovered = 0
        for entry in self.store.list_cases():
            try:
                case = self.store.get(entry["case_uuid"])
                with self.store.open_db(case) as conn, tx(conn):
                    cur = conn.execute(
                        "UPDATE jobs SET status = 'interrupted', finished_at = ?,"
                        " message = 'interrupted by application restart'"
                        " WHERE status IN ('queued', 'running')", (utc_now(),))
                    if cur.rowcount:
                        recovered += cur.rowcount
                        conn.execute("UPDATE datasets SET status = 'interrupted'"
                                     " WHERE status = 'ingesting'")
                        audit.append(conn, case.case_uuid, Actor.system(), "job.recovered",
                                     payload={"interrupted_jobs": cur.rowcount})
            except Exception:  # noqa: BLE001 - one damaged case must not stop start-up
                log.exception("job recovery failed for case %s", entry.get("case_uuid"))
        return recovered

    def shutdown(self) -> None:
        with self._lock:
            for ctx in self._active.values():
                ctx._shutdown.set()
        self._pool.shutdown(wait=True, cancel_futures=True)
