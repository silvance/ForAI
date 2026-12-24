"""In-process background jobs with state and checkpoints in the case database.

A job handler receives a :class:`JobContext`, opens its own connection, and commits its
checkpoint in the same transaction as each batch of work, so a restart can resume from
the last committed batch.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from forai import audit
from forai.audit import Actor
from forai.cases import CaseRef, CaseStore
from forai.db import tx
from forai.errors import AppError, Conflict, NotFound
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
    resumed: bool = False            # this run of the job goes on where an earlier one stopped
    stop_reason: str = ""            # why it was asked to stop, when the workbench asked
    # Set in the transaction that stores the final state: whoever reads that state finds
    # that the job holds nothing any more.
    done: bool = False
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
# Looked at before a job of this kind is resumed: refuses (raises) what must not go on, and
# gives what the log entry of the resumption says besides. (connection, parameters)
BeforeResume = Callable[[Any, dict[str, Any]], dict[str, Any]]

ACCOUNT_DISABLED = "the account this work was started under was disabled"


class JobManager:
    def __init__(self, store: CaseStore, max_workers: int = 2):
        self.store = store
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="forai-job")
        self._handlers: dict[str, Handler] = {}
        self._active: dict[tuple[str, int], JobContext] = {}
        self._before_resume: dict[str, BeforeResume] = {}
        self._closing: set[str] = set()       # cases that are being archived or deleted
        self._stopped: dict[str, str] = {}    # examiner identifier -> why nothing starts for them
        self._lock = threading.Lock()

    def register(self, kind: str, handler: Handler, before_resume: BeforeResume | None = None) -> None:
        self._handlers[kind] = handler
        if before_resume is not None:
            self._before_resume[kind] = before_resume

    # ---- submission -----------------------------------------------------------------

    def _exclusive_clash(self, case_uuid: str, key: str | None) -> bool:
        if not key:
            return False
        return any(cu == case_uuid and ctx.params.get("_exclusive") == key
                   for (cu, _), ctx in self._active.items() if not ctx.done)

    def running(self, case: CaseRef, exclusive: str) -> bool:
        """Whether a job with this exclusive key is queued or running for the case."""
        with self._lock:
            return self._exclusive_clash(case.case_uuid, exclusive)

    def _admit(self, case: CaseRef, actor: Actor) -> None:
        """Refuse work that would begin while its case is being archived or deleted, or for
        an account that has been disabled since the request came in. Under the lock."""
        if case.case_uuid in self._closing:
            raise Conflict("this case is being archived or deleted", code="case_busy")
        if actor.id in self._stopped:
            raise AppError(self._stopped[actor.id], code="account_disabled", status_code=403)

    def submit(self, case: CaseRef, kind: str, params: dict[str, Any], actor: Actor, *,
               exclusive: str | None = None) -> int:
        if kind not in self._handlers:
            raise NotFound(f"unknown job kind {kind!r}")
        params = {**params, "_exclusive": exclusive} if exclusive else dict(params)
        with self._lock:
            self._admit(case, actor)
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
            self._admit(case, actor)
            running = self._active.get((case.case_uuid, job_id))
            if running is not None and not running.done:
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
                before = self._before_resume.get(row["kind"])
                more = before(conn, params) if before else {}
                with tx(conn):
                    conn.execute("UPDATE jobs SET status = 'queued', error = '',"
                                 " cancel_requested = 0, finished_at = NULL WHERE id = ?", (job_id,))
                    audit.append(conn, case.case_uuid, actor, "job.resumed", object_type="job",
                                 object_id=job_id, payload={**more, "kind": row["kind"]})
            self._start(case, job_id, row["kind"], params, actor, json.loads(row["checkpoint_json"]),
                        resumed=True)
        return job_id

    def _start(self, case: CaseRef, job_id: int, kind: str, params: dict[str, Any], actor: Actor,
               checkpoint: dict[str, Any], resumed: bool = False) -> None:
        ctx = JobContext(self.store, case, job_id, kind, params, actor, checkpoint, resumed=resumed)
        key = (case.case_uuid, job_id)
        self._active[key] = ctx
        self._pool.submit(self._run, ctx)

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
            status, error = "cancelled", ctx.stop_reason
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
                ctx.done = True
        except Exception:  # noqa: BLE001
            log.exception("could not record final state of job %s", ctx.job_id)
        finally:
            with self._lock:
                key = (ctx.case.case_uuid, ctx.job_id)
                if self._active.get(key) is ctx:         # it can have been resumed by now
                    del self._active[key]

    # ---- control and inspection -----------------------------------------------------

    def cancel(self, case: CaseRef, job_id: int, actor: Actor) -> None:
        with self._lock:
            ctx = self._active.get((case.case_uuid, job_id))
        if ctx is None or ctx.done:
            raise Conflict("job is not running")
        ctx._cancel.set()
        with self.store.open_db(case) as conn, tx(conn):
            conn.execute("UPDATE jobs SET cancel_requested = 1 WHERE id = ?", (job_id,))
            audit.append(conn, case.case_uuid, actor, "job.cancel_requested", object_type="job",
                         object_id=job_id)

    def stop_for(self, examiner_id: str, reason: str) -> list[JobContext]:
        """Ask every job of an examiner to stop, and start none for them until ``allow``.
        As when somebody cancels a job: it ends at its next step, what it has done is kept,
        and another examiner can resume it. Waits for nothing; ``log_stopped`` with what
        this returns writes the entries."""
        with self._lock:
            self._stopped[examiner_id] = reason
            asked = [ctx for ctx in self._active.values()
                     if ctx.actor.id == examiner_id and not ctx.done and not ctx._cancel.is_set()]
            for ctx in asked:
                ctx.stop_reason = reason
                ctx._cancel.set()
        return asked

    def log_stopped(self, asked: list[JobContext]) -> None:
        """An entry of the workbench itself in the log of each case, with the reason."""
        for ctx in asked:
            try:
                with self.store.open_db(ctx.case) as conn, tx(conn):
                    conn.execute("UPDATE jobs SET cancel_requested = 1 WHERE id = ?", (ctx.job_id,))
                    audit.append(conn, ctx.case.case_uuid, Actor.system(), "job.cancel_requested",
                                 object_type="job", object_id=ctx.job_id,
                                 payload={"reason": ctx.stop_reason, "examiner_id": ctx.actor.id})
            except Exception:  # noqa: BLE001 - the job stops all the same
                log.exception("could not record why job %s was asked to stop", ctx.job_id)

    def allow(self, examiner_id: str) -> None:
        with self._lock:
            self._stopped.pop(examiner_id, None)

    def refusal(self, examiner_id: str) -> str:
        """Why nothing is done for this examiner any more, or ""."""
        with self._lock:
            return self._stopped.get(examiner_id, "")

    @contextmanager
    def closing(self, case_uuid: str) -> Iterator[None]:
        """While a case is archived or deleted: no job runs for it, and none begins."""
        with self._lock:
            if case_uuid in self._closing:
                raise Conflict("this case is being archived or deleted", code="case_busy")
            if any(cu == case_uuid and not ctx.done for (cu, _), ctx in self._active.items()):
                raise Conflict("jobs are still running for this case; wait for them or cancel them "
                               "first", code="case_busy")
            self._closing.add(case_uuid)
        try:
            yield
        finally:
            with self._lock:
                self._closing.discard(case_uuid)

    def has_active(self, case_uuid: str) -> bool:
        with self._lock:
            return any(cu == case_uuid and not ctx.done for (cu, _), ctx in self._active.items())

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
                        left = [row[0] for row in conn.execute(
                            "SELECT id FROM datasets WHERE status = 'ingesting' ORDER BY id")]
                        conn.execute("UPDATE datasets SET status = 'interrupted'"
                                     " WHERE status = 'ingesting'")
                        audit.append(conn, case.case_uuid, Actor.system(), "job.recovered",
                                     payload={"interrupted_jobs": cur.rowcount,
                                              "interrupted_datasets": left})
            except Exception:  # noqa: BLE001 - one damaged case must not stop start-up
                log.exception("job recovery failed for case %s", entry.get("case_uuid"))
        return recovered

    def shutdown(self) -> None:
        with self._lock:
            for ctx in self._active.values():
                ctx._shutdown.set()
        self._pool.shutdown(wait=True, cancel_futures=True)
