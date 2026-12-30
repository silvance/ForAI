"""Workbench-level routes: status, settings, inference endpoint management."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from forai import __version__, audit
from forai.api.deps import (
    AppState,
    EndpointWatch,
    actor_or_system,
    get_examiner,
    get_state,
    require_administrator,
)
from forai.audit import Actor
from forai.auth import accounts
from forai.cases import REGISTRY_SCOPE
from forai.config import AppConfig, inference_trust
from forai.db import tx
from forai.errors import AppError, Conflict, Invalid
from forai.inference.base import InferenceError
from forai.inference.factory import build_provider
from forai.ingest import registry
from forai.pictures import describe
from forai.resources import snapshot
from forai.settings import (
    ExaminerProfile,
    InferenceSettings,
    load_inference,
    save,
)

router = APIRouter(prefix="/api")


def _inference_ca(config: AppConfig) -> dict[str, str] | None:
    """Which file an https:// inference endpoint is checked against, and the hash of what
    was read from it at the start; None where the configuration names none."""
    trust = inference_trust(config)
    return {"file": str(trust.file), "sha256": trust.sha256} if trust else None


def _public_inference(settings: InferenceSettings) -> dict[str, Any]:
    data = settings.model_dump()
    data["api_key_set"] = bool(data.pop("api_key"))
    return data


@router.get("/health")
def health(state: AppState = Depends(get_state)) -> dict[str, str]:
    return {"status": "ok", "version": __version__, "started_as": state.started_as}


@router.get("/status")
def status(state: AppState = Depends(get_state),
           examiner: ExaminerProfile = Depends(get_examiner)) -> dict[str, Any]:
    with state.store.registry() as reg:
        settings = load_inference(reg)
    inference: dict[str, Any] = {"provider": settings.provider, "base_url": settings.base_url,
                                 "chat_model": settings.chat_model,
                                 "embedding_model": settings.embedding_model,
                                 "vision_model": settings.vision_model, "ok": False,
                                 "version": "", "detail": "", "running": [], "network": "",
                                 "encrypted": None}
    try:
        provider, endpoint = build_provider(
            settings.model_copy(update={"connect_timeout_s": 2.0}), state.config)
    except AppError as exc:
        # An address the policy refuses: nothing is asked there, and nothing is said of the way.
        inference["detail"] = exc.message
    else:
        # What kind of address it is and whether the way there is encrypted is the address's
        # doing, not the server's: said at once, also before the server was heard. (On
        # Windows a closed local port takes two seconds to be found closed; the page said of
        # this machine's own address for that long what it says of a refused one.)
        inference.update(network=endpoint.network, encrypted=endpoint.url.lower().startswith("https://"))

        def asked() -> dict[str, Any]:
            try:
                heard = {**provider.health()}
                heard["running"] = provider.running() if heard["ok"] else []
            except AppError as exc:
                heard = {"ok": False, "version": "", "detail": exc.message, "running": []}
            return heard

        # Asked in a thread of its own and not waited for: see EndpointWatch.
        heard = state.endpoint.get(f"{settings.provider}|{settings.base_url}", asked)
        inference.update(heard if heard is not None else {"detail": EndpointWatch.NOT_YET})
    inference["started_here"] = (state.local_server.state() if state.local_server is not None
                                 else {"state": "off", "sentence": ""})
    return {
        "version": __version__,
        "examiner": examiner.model_dump(),
        "examiner_set": examiner.is_set,
        "accounts": state.config.accounts,
        "inference": inference,
        "jobs": state.jobs.active_summary(),
        "resources": snapshot(state.config.data_dir),
        "policy": {"allow_lan_inference": state.config.allow_lan_inference,
                   "allow_public_inference": state.config.allow_public_inference,
                   "path_import_enabled": bool(state.config.import_roots),
                   "import_roots": [str(p) for p in state.config.import_roots],
                   "bind_host": state.config.host,
                   "inference_ca": _inference_ca(state.config),
                   "start_ollama": state.config.start_ollama},
        "data_dir": str(state.config.data_dir),
    }


@router.get("/settings")
def get_settings(state: AppState = Depends(get_state),
                 examiner: ExaminerProfile = Depends(get_examiner)) -> dict[str, Any]:
    with state.store.registry() as reg:
        return {"examiner": examiner.model_dump(),
                "inference": _public_inference(load_inference(reg))}


@router.put("/settings/examiner")
def put_examiner(profile: ExaminerProfile, state: AppState = Depends(get_state)) -> dict[str, Any]:
    if state.config.accounts:
        # Who an examiner is comes from the account that is signed in, which only an
        # administrator changes: nobody names themselves.
        raise Conflict("with accounts switched on, the examiner's name and identifier are those of "
                       "the account; an administrator changes them", code="examiner_from_account")
    if not profile.is_set:
        raise Invalid("examiner name and identifier are required")
    with state.store.registry() as reg, tx(reg):
        save(reg, "examiner", profile)
        audit.append(reg, REGISTRY_SCOPE, Actor(profile.name, profile.examiner_id),
                     "settings.examiner_changed", payload=profile.model_dump())
    return profile.model_dump()


class InferenceUpdate(InferenceSettings):
    api_key: str | None = Field(default=None, max_length=500)  # None keeps the stored key


@router.put("/settings/inference", dependencies=[Depends(require_administrator)])
def put_inference(update: InferenceUpdate, state: AppState = Depends(get_state),
                  examiner: ExaminerProfile = Depends(get_examiner)) -> dict[str, Any]:
    with state.store.registry() as reg:
        current = load_inference(reg)
        data = update.model_dump()
        if data["api_key"] is None:
            # A stored key belongs to the endpoint it was entered for and is never carried
            # over to a different one.
            same = (data["provider"], data["base_url"]) == (current.provider, current.base_url)
            data["api_key"] = current.api_key if same else ""
        settings = InferenceSettings.model_validate(data)
        build_provider(settings, state.config)  # EndpointRejected when not permitted
        provider, _ = build_provider(
            settings.model_copy(update={"connect_timeout_s": min(settings.connect_timeout_s, 2.0)}),
            state.config)
        # Refuse a remote (cloud) or absent model at selection. If the endpoint cannot be
        # reached now, the choice is saved and checked again before every use.
        if settings.vision_model and not provider.takes_pictures:
            raise Invalid(describe.NOT_THIS_ENDPOINT, code="inference_no_pictures")
        for name, role in ((settings.chat_model, "completion"), (settings.embedding_model, "embedding"),
                           (settings.vision_model, "vision")):
            if not name:
                continue
            try:
                info = provider.model_info(name)
            except InferenceError as exc:
                if exc.kind in ("remote_model", "model_not_found"):
                    raise Invalid(exc.message, code=f"inference_{exc.kind}") from exc
                break  # endpoint not reachable or not answering: nothing more to learn now
            if role == "vision":
                # Stricter than for the other two: a model that says nothing about what it
                # can do is not given pictures either (see pictures/describe.py for why).
                if "vision" not in info.capabilities or "completion" not in info.capabilities:
                    raise Invalid(describe.without_vision(name, info.capabilities),
                                  code="inference_model_unsuitable")
                continue
            # Where the endpoint says what a model can do, a model chosen for something it
            # cannot do is refused now rather than at the first question or indexing run.
            if info.capabilities and role not in info.capabilities:
                use = "answer questions" if role == "completion" else "produce embeddings"
                raise Invalid(f"the endpoint reports that model {name!r} cannot {use} (it offers: "
                              f"{', '.join(info.capabilities)}); choose another model for this",
                              code="inference_model_unsuitable")
            if (role == "completion" and settings.think and info.capabilities
                    and "thinking" not in info.capabilities):
                raise Invalid(f"the endpoint reports that model {name!r} has no thinking mode; set "
                              "\"Model reasoning (“thinking”)\" to Model default or Off",
                              code="inference_model_unsuitable")
        with tx(reg):
            save(reg, "inference", settings)
            audit.append(reg, REGISTRY_SCOPE, actor_or_system(examiner), "settings.inference_changed",
                         payload=_public_inference(settings))
    state.endpoint.forget()
    if state.local_server is not None:
        state.local_server.want(settings)
    state.model_cache.clear()
    return _public_inference(settings)


class EndpointTest(BaseModel):
    provider: Literal["ollama", "openai_compatible"] | None = None
    base_url: str | None = Field(default=None, max_length=500)


@router.post("/inference/test", dependencies=[Depends(require_administrator)])
def test_endpoint(body: EndpointTest, state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Check an endpoint against the policy and try to reach it. Nothing is saved."""
    with state.store.registry() as reg:
        settings = load_inference(reg)
    changes = {k: v for k, v in body.model_dump().items() if v}
    tested = InferenceSettings.model_validate({**settings.model_dump(), **changes})
    if (tested.provider, tested.base_url) != (settings.provider, settings.base_url):
        tested = tested.model_copy(update={"api_key": ""})  # the stored key stays with its endpoint
    settings = tested
    provider, endpoint = build_provider(settings, state.config)
    result = provider.health()
    models: list[dict[str, Any]] = []
    if result["ok"]:
        try:
            models = [m.as_dict() for m in provider.list_models()]
        except InferenceError as exc:
            result = {"ok": False, "version": result["version"], "detail": exc.message}
    return {**result, "network": endpoint.network, "base_url": endpoint.url,
            "models": len(models), "remote_models": sum(1 for m in models if m["remote"]),
            "model_list": [{**m, "selectable": not m["remote"]} for m in models]}


@router.get("/inference/models")
def list_models(state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.registry() as reg:
        settings = load_inference(reg)
    provider, _ = build_provider(settings, state.config)
    try:
        models = provider.list_models()
    except InferenceError as exc:
        raise AppError(exc.message, code=f"inference_{exc.kind}", status_code=503) from exc
    return {"models": [{**m.as_dict(), "selectable": not m.remote} for m in models],
            "note": "Models served from a remote host (cloud) are listed but cannot be selected."}


@router.get("/inference/models/{name:path}")
def model_details(name: str, state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.registry() as reg:
        settings = load_inference(reg)
    provider, _ = build_provider(settings, state.config)
    try:
        return provider.model_info(name).as_dict()
    except InferenceError as exc:
        raise AppError(exc.message, code=f"inference_{exc.kind}",
                       status_code=503 if exc.kind in ("connection", "timeout") else 422) from exc


@router.get("/importers")
def importers() -> dict[str, Any]:
    return {"importers": [{"name": i.name, "label": i.label, "version": i.version,
                           "extensions": list(i.extensions)} for i in registry.all_importers()]}


@router.get("/audit", dependencies=[Depends(require_administrator)])
def registry_audit(after_seq: int = 0, limit: int = 200, newest_first: bool = False,
                   state: AppState = Depends(get_state)) -> dict[str, Any]:
    with state.store.registry() as reg:
        rows = [dict(r) for r in reg.execute(
            "SELECT * FROM audit_log WHERE seq > ? ORDER BY seq " + ("DESC" if newest_first else "ASC")
            + " LIMIT ?", (after_seq, max(1, min(limit, 1000))))]
        verification = audit.verify(reg, REGISTRY_SCOPE)
        # Where accounts are used: the accounts as stored, against what the log says.
        compared = accounts.compared_with_log(reg) if state.config.accounts else None
    return {"entries": rows, "verification": verification, "accounts": compared}
