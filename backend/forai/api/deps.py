from __future__ import annotations

import asyncio
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import Depends, Request

from forai import audit
from forai.audit import Actor
from forai.auth.sessions import Session, Sessions, Throttle
from forai.cases import CaseRef, CaseStore
from forai.config import AppConfig
from forai.db import tx
from forai.errors import AppError, Conflict
from forai.jobs import JobContext, JobManager
from forai.security import SESSION_SCOPE
from forai.settings import ExaminerProfile, load_examiner


class Answering(asyncio.Event):
    """An answer that is being generated: the signal that ends it, who asked, and - when
    the workbench ends it - why."""

    def __init__(self, examiner_id: str):
        super().__init__()
        self.examiner_id = examiner_id
        self.reason = ""
        self._loop = asyncio.get_running_loop()

    def stop(self, reason: str) -> None:
        """From any thread. Ends the answer at its next piece."""
        self.reason = reason
        self._loop.call_soon_threadsafe(self.set)


@dataclass
class AppState:
    config: AppConfig
    store: CaseStore
    jobs: JobManager
    # (case_uuid, run_uuid) -> cancel signal, for every answer being generated.
    active_runs: dict[tuple[str, str], asyncio.Event] = field(default_factory=dict)
    health_cache: tuple[float, str, dict[str, Any]] = (0.0, "", {})
    # (provider, endpoint, model) -> (time, ModelInfo or error text); for status polling only.
    model_cache: dict[tuple[str, str, str], tuple[float, Any]] = field(default_factory=dict)
    # With accounts switched on (config.accounts); None without.
    sessions: Sessions | None = None
    throttle: Throttle = field(default_factory=Throttle)
    # Held by the last step of a sign-in and by every change of an account together with
    # what it does to sessions, so that no session begins from a state that is gone.
    # Taken before a transaction of the registry, never inside one; nothing is hashed
    # while it is held.
    account_lock: threading.Lock = field(default_factory=threading.Lock)
    # Made anew at every start and given by /api/health: by it the start command knows
    # that what answers at an address is this server and not another program.
    started_as: str = field(default_factory=lambda: secrets.token_hex(16))

    def busy(self, case_uuid: str) -> str | None:
        """Why the case cannot be archived, exported or deleted right now, if it cannot."""
        if self.jobs.has_active(case_uuid):
            return "jobs are still running for this case; wait for them or cancel them first"
        return self.answering(case_uuid)

    def answering(self, case_uuid: str) -> str | None:
        if any(key[0] == case_uuid for key in list(self.active_runs)):
            return "an answer is still being generated for this case; wait for it or cancel it first"
        return None

    def stop_work_of(self, examiner_id: str, reason: str) -> list[JobContext]:
        """An account was disabled: its jobs are asked to stop and its answers end. Gives
        the jobs, for ``JobManager.log_stopped``."""
        asked = self.jobs.stop_for(examiner_id, reason)
        for run in list(self.active_runs.values()):
            if isinstance(run, Answering) and run.examiner_id == examiner_id:
                run.stop(reason)
        return asked

    def cached_health(self, key: str) -> dict[str, Any] | None:
        stamp, cached_key, value = self.health_cache
        if cached_key == key and time.monotonic() - stamp < 5.0:
            return value
        return None


def get_state(request: Request) -> AppState:
    return request.app.state.forai


def get_session(request: Request) -> Session | None:
    """The session of the request; None when accounts are off."""
    return request.scope.get(SESSION_SCOPE)


def _signed_in(request: Request) -> Session:
    session = get_session(request)
    if session is None:        # the request guard refuses these before any route; not relied on
        raise AppError("sign in first", code="sign_in_required", status_code=401)
    return session


def get_examiner(request: Request, state: AppState = Depends(get_state)) -> ExaminerProfile:
    """Who is acting: the account that is signed in, or without accounts the one examiner
    profile of this workbench."""
    if state.config.accounts:
        session = _signed_in(request)
        return ExaminerProfile(name=session.examiner_name, examiner_id=session.examiner_id,
                               organization=session.organization)
    with state.store.registry() as reg:
        return load_examiner(reg)


def get_actor(profile: ExaminerProfile = Depends(get_examiner)) -> Actor:
    """The examiner performing the action. Actions that change or analyse case data are
    refused until it is known who that is, so that every audit entry is attributable."""
    if not profile.is_set:
        raise AppError("set the examiner name and identifier in Settings first",
                       code="examiner_required", status_code=428)
    return Actor(name=profile.name, id=profile.examiner_id)


def actor_or_system(profile: ExaminerProfile) -> Actor:
    """For what can be done before an examiner profile is filled in, and is logged."""
    return Actor(profile.name, profile.examiner_id) if profile.is_set else Actor.system()


def require_administrator(request: Request, state: AppState = Depends(get_state)) -> None:
    """With accounts: only for an administrator. Without: the one examiner may do it."""
    if state.config.accounts and _signed_in(request).role != "administrator":
        raise AppError("only an administrator can do this", code="administrator_required",
                       status_code=403)


def get_case_entry(case_uuid: str, state: AppState = Depends(get_state)) -> CaseRef:
    """The case as the registry names it, for a route that gives nothing of the case and
    has to work when its database does not: the deletion. Every other route takes
    ``get_case``."""
    return state.store.get(case_uuid)


def get_case(request: Request, case: CaseRef = Depends(get_case_entry),
             state: AppState = Depends(get_state)) -> CaseRef:
    session = get_session(request)
    if session is None or state.sessions is None:
        return case

    def log() -> None:
        with state.store.open_db(case) as conn, tx(conn):
            audit.append(conn, case.case_uuid, Actor(session.examiner_name, session.examiner_id),
                         "case.accessed", object_type="case", object_id=case.case_uuid,
                         payload={"address": session.address, "username": session.username})

    # Several examiners work on a case as long as that is documented: the first time in a
    # session that an examiner opens a case goes into the case's own log, before any
    # request of that session is given anything of the case.
    state.sessions.open_case(session, case.case_uuid, log)
    return case


def get_open_case(case: CaseRef = Depends(get_case)) -> CaseRef:
    if case.status != "open":
        raise Conflict("this case is archived and read-only; reopen it to make changes",
                       code="case_archived")
    return case
