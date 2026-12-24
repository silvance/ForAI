"""Sign-in, sign-out and the administration of accounts (DECISIONS.md D-34).

Every route here answers 404 when accounts are switched off: the single-examiner
workbench has no such thing. Which requests need no session is decided in
``forai/security.py``, not here.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from forai import audit
from forai.api.deps import AppState, get_actor, get_session, get_state, require_administrator
from forai.audit import Actor
from forai.auth import accounts
from forai.auth.sessions import Session
from forai.cases import REGISTRY_SCOPE
from forai.config import is_loopback
from forai.db import tx
from forai.errors import AppError, Invalid, NotFound
from forai.jobs import ACCOUNT_DISABLED, JobContext
from forai.security import SESSION_SCOPE, cookie_name

router = APIRouter(prefix="/api")
_SYSTEM = Actor.system()


class SignIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=accounts.MAX_PASSWORD)


class OwnPassword(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    current_password: str = Field(min_length=1, max_length=accounts.MAX_PASSWORD)
    new_password: str = Field(min_length=1, max_length=accounts.MAX_PASSWORD)


def _on(state: AppState = Depends(get_state)) -> AppState:
    if not state.config.accounts or state.sessions is None:
        raise NotFound("accounts are not switched on for this workbench")
    return state


def _address(request: Request) -> str:
    return request.client.host if request.client else ""


def _tls(state: AppState) -> bool:
    return state.config.tls_certificate is not None


def _here(request: Request) -> bool:
    """Whether the request comes from this machine itself, to this machine's own name."""
    host = request.headers.get("host", "").rsplit(":", 1)[0] if "]" not in request.headers.get(
        "host", "") else request.headers.get("host", "").rsplit("]", 1)[0] + "]"
    return is_loopback(_address(request)) and is_loopback(host)


def _log(state: AppState, actor: Actor, action: str, payload: dict[str, Any]) -> None:
    with state.store.registry() as reg, tx(reg):
        audit.append(reg, REGISTRY_SCOPE, actor, action, object_type="account", payload=payload)


@router.get("/session")
def session_info(request: Request, state: AppState = Depends(get_state)) -> dict[str, Any]:
    """What the page needs before anyone is signed in. Says nothing of cases or accounts."""
    if not state.config.accounts:
        return {"accounts": False, "signed_in": False, "account": None, "must_change_password": False,
                "first_account": False, "encrypted": _tls(state)}
    session = get_session(request)
    with state.store.registry() as reg:
        none_yet = accounts.count(reg) == 0
    return {"accounts": True, "signed_in": session is not None,
            "account": session.public() if session else None,
            "must_change_password": bool(session and session.must_change_password),
            # "here": the first account can be made from this browser; "elsewhere": it has
            # to be made on the server machine; False: accounts exist.
            "first_account": ("here" if _here(request) else "elsewhere") if none_yet else False,
            "encrypted": _tls(state),
            "idle_minutes": state.config.session_idle_minutes}


def _throttled(wait: int) -> AppError:
    return AppError(f"too many failed sign-ins; try again in {wait} second(s)",
                    code="sign_in_throttled", status_code=429)


def _refused() -> AppError:
    # One answer for a wrong name, a wrong password and a disabled account.
    return AppError("the sign-in name or the password is not right", code="sign_in_failed",
                    status_code=401)


def _end(state: AppState, session: Session) -> None:
    assert state.sessions is not None
    if state.sessions.end(session):
        _log(state, Actor(session.examiner_name, session.examiner_id), "account.signed_out",
             {"username": session.username, "address": session.address})


@router.post("/session")
def sign_in(body: SignIn, request: Request, response: Response,
            state: AppState = Depends(_on)) -> dict[str, Any]:
    name = accounts.sign_in_name(body.username)
    address = _address(request)
    # What no account can be called is not counted by name: only its address is.
    keys = (*((("name", name),) if name else ()), ("address", address))
    if wait := state.throttle.reserve(*keys):
        raise _throttled(wait)
    try:
        with state.store.registry() as reg:
            row = accounts.checked(reg, name, body.password)
        signed_in = _begin(state, request, row, address) if row is not None else None
        if signed_in is None:
            closed = state.throttle.failed(*keys)
            with state.store.registry() as reg:
                known = accounts.known(reg, name)
            # What was typed as a name is logged only when it is the name of an account:
            # people type their password into the wrong field, and the log is read by others.
            _log(state, _SYSTEM, "account.sign_in_failed",
                 {"username": name if known else None, "known_name": known, "address": address,
                  "closed_for_seconds": closed})
            raise _refused()
        state.throttle.succeeded(keys[0])
    finally:
        state.throttle.release(*keys)
    account, token = signed_in
    response.set_cookie(cookie_name(_tls(state)), token, httponly=True, samesite="strict",
                        secure=_tls(state), path="/")
    return {"account": {k: account[k] for k in ("id", "username", "examiner_name", "examiner_id",
                                                "organization", "role")},
            "must_change_password": account["must_change_password"]}


def _begin(state: AppState, request: Request, row: sqlite3.Row,
           address: str) -> tuple[dict[str, Any], str] | None:
    """The last step of a sign-in, in one piece with every change of an account: the
    password took a while to compare, and the account may be another one by now."""
    assert state.sessions is not None
    with state.account_lock:
        with state.store.registry() as reg:
            account = accounts.unchanged(reg, row)
        if account is None:
            return None
        former = get_session(request)
        if former is not None:          # nobody could sign it out from this browser any more
            _end(state, former)
        _log(state, Actor(account["examiner_name"], account["examiner_id"]), "account.signed_in",
             {"username": account["username"], "address": address})
        token = state.sessions.begin(account, address)
    # The answer is one to the new session (forai/security.py names it in a header).
    request.scope[SESSION_SCOPE] = state.sessions.find(token)
    return account, token


@router.delete("/session")
def sign_out(request: Request, response: Response, state: AppState = Depends(_on)) -> dict[str, Any]:
    session = get_session(request)
    if session is not None:
        _end(state, session)
        request.scope[SESSION_SCOPE] = None
    response.delete_cookie(cookie_name(_tls(state)), path="/", httponly=True, samesite="strict",
                           secure=_tls(state))
    return {"signed_in": False}


@router.post("/session/password")
def change_own_password(body: OwnPassword, request: Request,
                        state: AppState = Depends(_on)) -> dict[str, Any]:
    session = get_session(request)
    assert session is not None and state.sessions is not None    # the guard refuses others
    actor = Actor(session.examiner_name, session.examiner_id)
    key = ("name", session.username)
    if wait := state.throttle.reserve(key):
        raise _throttled(wait)
    try:
        with state.store.registry() as reg:
            row = accounts.checked(reg, session.username, body.current_password)
        if row is None:
            closed = state.throttle.failed(key)
            _log(state, actor, "account.password_check_failed",
                 {"username": session.username, "address": _address(request),
                  "closed_for_seconds": closed})
            raise AppError("the current password is not right", code="sign_in_failed", status_code=401)
    finally:
        state.throttle.release(key)
    if accounts.same_password(body.new_password) == accounts.same_password(body.current_password):
        raise Invalid("the new password must differ from the current one", code="password_same")
    with state.store.registry() as reg:
        stored = accounts.prepared_password(reg, session.account_id, body.new_password)
        with state.account_lock:
            account = accounts.store_password(reg, session.account_id, stored, actor,
                                              replaces=row["password_json"])
            # Whoever else holds a session of this account is signed out; this one goes on.
            state.sessions.end_account(session.account_id, keep=session)
            state.sessions.update_account(account)
    return {"must_change_password": False}


@router.post("/accounts/first", status_code=201)
def first_account(body: accounts.NewAccount, request: Request,
                  state: AppState = Depends(_on)) -> dict[str, Any]:
    """The first account, an administrator: only from the server machine itself, and only
    while no account exists. After that, accounts are made by an administrator."""
    if not _here(request):
        raise AppError("the first account is made on the server machine itself: in a browser there "
                       "under the address 127.0.0.1, or with the command start-forai "
                       "--first-account SIGN-IN-NAME", code="not_this_machine",
                       status_code=403)
    with state.store.registry() as reg:
        return accounts.create_first(reg, body)


@router.get("/accounts", dependencies=[Depends(require_administrator)])
def list_accounts(state: AppState = Depends(_on)) -> dict[str, Any]:
    with state.store.registry() as reg:
        return {"accounts": accounts.listed(reg), "signed_in": state.sessions.active()
                if state.sessions else 0}


@router.post("/accounts", status_code=201, dependencies=[Depends(require_administrator)])
def create_account(body: accounts.NewAccount, state: AppState = Depends(_on),
                   actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    with state.store.registry() as reg:
        return accounts.create(reg, body, actor)


@router.patch("/accounts/{account_id}", dependencies=[Depends(require_administrator)])
def change_account(account_id: int, body: accounts.AccountChange, state: AppState = Depends(_on),
                   actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    assert state.sessions is not None
    stopped: list[JobContext] = []
    with state.account_lock, state.store.registry() as reg:
        account = accounts.change(reg, account_id, body, actor)
        if account["disabled"]:
            state.sessions.end_account(account_id)
            # Before the lock is given up: nothing of the account begins after this.
            stopped = state.stop_work_of(account["examiner_id"], ACCOUNT_DISABLED)
        else:
            state.jobs.allow(account["examiner_id"])
            state.sessions.update_account(account)
    state.jobs.log_stopped(stopped)     # not under the lock: a case's database can make it wait
    return account


@router.post("/accounts/{account_id}/password", dependencies=[Depends(require_administrator)])
def reset_password(account_id: int, body: accounts.Password, request: Request,
                   state: AppState = Depends(_on), actor: Actor = Depends(get_actor)) -> dict[str, Any]:
    """A password set by an administrator. Its owner has to replace it at the next sign-in,
    so that nobody else knows the password an examiner's actions are made under."""
    session: Session | None = get_session(request)
    if session is not None and session.account_id == account_id:
        raise Invalid("change your own password under your name, with your current password",
                      code="own_password")
    assert state.sessions is not None
    with state.store.registry() as reg:
        stored = accounts.prepared_password(reg, account_id, body.password)
        with state.account_lock:
            account = accounts.store_password(reg, account_id, stored, actor)
            state.sessions.end_account(account_id)
    return account
