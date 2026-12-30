"""Application factory."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from forai import __version__, audit
from forai.api import (
    accounts,
    ai,
    annotations,
    case_data,
    cases,
    comms,
    correlation,
    documents,
    entities,
    pictures,
    reports,
    system,
    timeline,
    translation,
    triage,
)
from forai.api.deps import AppState
from forai.audit import Actor
from forai.auth.sessions import Sessions
from forai.cases import REGISTRY_SCOPE, CaseStore
from forai.comms.derive import run_derivation
from forai.comms.summary import run_summary
from forai.config import AppConfig, load_config, start_refusal
from forai.db import tx
from forai.db.core import SchemaError, is_busy
from forai.documents.analysis import run_analysis
from forai.entities.names import run_name_suggestion
from forai.entities.service import run_extraction
from forai.errors import AppError
from forai.inference.base import InferenceError
from forai.inference.local_server import LocalServer
from forai.ingest import registry
from forai.ingest.pipeline import before_resume, run_ingest
from forai.instance import InstanceLock
from forai.jobs import JobManager
from forai.pictures.describe import run_descriptions
from forai.search.embedding import run_embedding
from forai.security import RequestGuard
from forai.settings import load_inference
from forai.translation.work import run_detection, run_translation
from forai.triage.assess import run_assessment

log = logging.getLogger("forai")


def create_app(config: AppConfig | None = None) -> FastAPI:
    config = config or load_config()
    refusal = start_refusal(config)
    if refusal:
        raise RuntimeError(refusal)
    store = CaseStore(config)
    registry.load_builtin(config.extra_importer_modules)
    jobs = JobManager(store, max_workers=config.max_concurrent_jobs)
    jobs.register("ingest", run_ingest, before_resume)
    jobs.register("embed", run_embedding)
    jobs.register("entities", run_extraction)
    jobs.register("entity_names", run_name_suggestion)
    jobs.register("comms", run_derivation)
    jobs.register("comm_summary", run_summary)
    jobs.register("triage", run_assessment)
    jobs.register("scripts", run_detection)
    jobs.register("translation", run_translation)
    jobs.register("picture_descriptions", run_descriptions)
    jobs.register("document_analysis", run_analysis)
    lock = InstanceLock(config.data_dir / "forai.lock")

    def server_started(what: dict[str, Any]) -> None:
        # Which program answers the workbench's requests from now on, by whose doing.
        with store.registry() as reg, tx(reg):
            audit.append(reg, REGISTRY_SCOPE, Actor.system(), "inference.server_started", payload=what)

    local_server = LocalServer(config, logged=server_started)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Before anything in the data directory is created, migrated or read: a second
        # server would otherwise upgrade the registry under the first one, and take its
        # running jobs for leftovers of a crash.
        lock.acquire()
        try:
            store.init()
            recovered = jobs.recover()
            if recovered:
                log.warning("%d job(s) were interrupted by the previous shutdown and can be resumed",
                            recovered)
            with store.registry() as reg:
                local_server.want(load_inference(reg))      # not waited for
            yield
            jobs.shutdown()
        finally:
            local_server.end()
            lock.release()

    # The interactive API documentation pages load assets from a CDN, so they are disabled.
    # The web framework can send traces, metrics and logs of requests to an address named
    # in the environment. Not this application, whatever the environment says.
    app = FastAPI(title="ForAI Workbench", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url="/api/openapi.json",
                  telemetry={"auto_configure": False, "tracing": False, "metrics": False, "logs": False})
    sessions = Sessions(config.session_idle_minutes * 60, config.session_hours * 3600) \
        if config.accounts else None
    app.state.forai = AppState(config=config, store=store, jobs=jobs, sessions=sessions,
                               local_server=local_server)

    def error(status: int, code: str, message: str) -> JSONResponse:
        return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})

    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return error(exc.status_code, exc.code, exc.message)

    @app.exception_handler(InferenceError)
    async def _inference_error(_: Request, exc: InferenceError) -> JSONResponse:
        return error(503 if exc.kind in ("connection", "timeout") else 502,
                     f"inference_{exc.kind}", exc.message)

    @app.exception_handler(SchemaError)
    async def _schema_error(_: Request, exc: SchemaError) -> JSONResponse:
        return error(500, "schema_error", str(exc))

    @app.exception_handler(sqlite3.OperationalError)
    async def _database_error(_: Request, exc: sqlite3.OperationalError) -> JSONResponse:
        if not is_busy(exc):
            raise exc
        return error(503, "database_busy", "another task has been writing to this database for longer "
                                           "than this request waits; try again in a moment")

    @app.exception_handler(OverflowError)
    async def _too_large(_: Request, exc: OverflowError) -> JSONResponse:
        # e.g. an identifier beyond the 64-bit range the database can hold
        return error(422, "invalid", "a number in the request is out of range")

    @app.exception_handler(UnicodeEncodeError)
    async def _unencodable(_: Request, exc: UnicodeEncodeError) -> JSONResponse:
        # e.g. an unpaired surrogate, which cannot be stored or searched for as UTF-8
        return error(422, "invalid", "the request contains text that is not valid Unicode")

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        return error(422, "invalid", f"{where}: {first.get('msg', 'invalid request')}".strip(": "))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return error(exc.status_code, "http_error", str(exc.detail))

    for module in (system, accounts, cases, case_data, ai, annotations, timeline, entities, comms, triage,
                   translation, reports, correlation, pictures, documents):
        app.include_router(module.router)

    dist = config.frontend_dist
    if dist is not None and (dist / "index.html").is_file():
        root = dist.resolve()

        @app.get("/{path:path}", include_in_schema=False)
        async def _frontend(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise StarletteHTTPException(status_code=404, detail="not found")
            candidate = (root / path).resolve()
            if path and candidate.is_file() and root in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})

    app.add_middleware(RequestGuard, allowed_hosts=config.allowed_hosts, sessions=sessions,
                       tls=config.tls_certificate is not None)
    return app


def frontend_available(config: AppConfig) -> bool:
    return config.frontend_dist is not None and Path(config.frontend_dist, "index.html").is_file()
