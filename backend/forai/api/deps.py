from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import Depends, Request

from forai.audit import Actor
from forai.cases import CaseRef, CaseStore
from forai.config import AppConfig
from forai.errors import AppError, Conflict
from forai.jobs import JobManager
from forai.settings import load_examiner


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

    def busy(self, case_uuid: str) -> str | None:
        """Why the case cannot be archived, exported or deleted right now, if it cannot."""
        if self.jobs.has_active(case_uuid):
            return "jobs are still running for this case; wait for them or cancel them first"
        if any(key[0] == case_uuid for key in self.active_runs):
            return "an answer is still being generated for this case; wait for it or cancel it first"
        return None

    def cached_health(self, key: str) -> dict[str, Any] | None:
        stamp, cached_key, value = self.health_cache
        if cached_key == key and time.monotonic() - stamp < 5.0:
            return value
        return None


def get_state(request: Request) -> AppState:
    return request.app.state.forai


def get_actor(state: AppState = Depends(get_state)) -> Actor:
    """The examiner performing the action. Actions that change or analyse case data are
    refused until an examiner profile exists, so that every audit entry is attributable."""
    with state.store.registry() as reg:
        profile = load_examiner(reg)
    if not profile.is_set:
        raise AppError("set the examiner name and identifier in Settings first",
                       code="examiner_required", status_code=428)
    return Actor(name=profile.name, id=profile.examiner_id)


def get_case(case_uuid: str, state: AppState = Depends(get_state)) -> CaseRef:
    return state.store.get(case_uuid)


def get_open_case(case: CaseRef = Depends(get_case)) -> CaseRef:
    if case.status != "open":
        raise Conflict("this case is archived and read-only; reopen it to make changes",
                       code="case_archived")
    return case
