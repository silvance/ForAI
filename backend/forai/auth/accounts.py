"""Accounts in the registry: who may sign in, and as which examiner.

A password is never stored, logged or returned: what is kept is a scrypt hash with a
salt of its own (standard library). An account is disabled, never deleted, and its
sign-in name and examiner identifier never change - log entries name a person by them.
Every change is written to the registry's log in the same transaction.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from forai import audit
from forai.audit import Actor
from forai.cases import REGISTRY_SCOPE
from forai.db import tx
from forai.errors import Conflict, Invalid, NotFound
from forai.util import canonical_json, sha256_hex, utc_now

Role = Literal["administrator", "examiner"]
MIN_PASSWORD = 12
MAX_PASSWORD = 256            # characters; more is refused, not shortened
MAX_ACCOUNTS = 1000
FIRST = "first account"
# scrypt: 2**15 blocks of 8 * 128 bytes are 32 MiB for one hash, and about a tenth of a
# second. At most _AT_ONCE are computed at the same time, whatever arrives.
_N, _R, _P, _LENGTH = 2**15, 8, 1, 32
_MAX_MEMORY = 64 * 1024 * 1024
_AT_ONCE = threading.BoundedSemaphore(4)
_USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{1,62}[a-z0-9]")
# Characters without a shape of their own (control and format characters), and those that
# are no character: half a surrogate pair, private use, not assigned.
_UNSEEN = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})
_RESERVED = frozenset({"system", FIRST})     # identifiers the workbench itself writes
_COLUMNS = ("id, username, examiner_name, examiner_id, organization, role, disabled,"
            " must_change_password, created_at, created_by, updated_at")


def sign_in_name(value: str) -> str | None:
    """The sign-in name that ``value`` stands for, or None when no account can have it.
    The one place that decides it: what is counted, looked up and logged is this."""
    name = value.strip().lower()
    return name if _USERNAME.fullmatch(name) else None


def _line(value: str, longest: int) -> str:
    """A name as it is written into log entries: one line, in one Unicode form (NFC),
    without characters that cannot be seen or are none (a space stands in their place)."""
    seen = "".join(" " if unicodedata.category(ch) in _UNSEEN else ch
                   for ch in unicodedata.normalize("NFC", value))
    line = " ".join(seen.split())
    if len(line) > longest:
        raise ValueError(f"at most {longest} characters")
    return line


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Password(_Strict):
    password: str = Field(min_length=1, max_length=MAX_PASSWORD)


class NewAccount(_Strict):
    username: str = Field(min_length=3, max_length=64)
    examiner_name: str = Field(min_length=1, max_length=200)
    examiner_id: str = Field(min_length=1, max_length=100)
    organization: str = Field(default="", max_length=200)
    role: Role = "examiner"
    password: str = Field(min_length=1, max_length=MAX_PASSWORD)

    @field_validator("username")
    @classmethod
    def _username(cls, value: str) -> str:
        name = sign_in_name(value)
        if name is None:
            raise ValueError("a sign-in name is 3 to 64 of the letters a to z, digits, '.', '_' and '-', "
                             "and begins and ends with a letter or digit")
        return name

    @field_validator("examiner_name", "organization")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return _line(value, 200)

    @field_validator("examiner_id")
    @classmethod
    def _identifier(cls, value: str) -> str:
        return _line(value, 100)


class AccountChange(_Strict):
    examiner_name: str | None = Field(default=None, min_length=1, max_length=200)
    organization: str | None = Field(default=None, max_length=200)
    role: Role | None = None
    disabled: bool | None = None

    @field_validator("examiner_name", "organization")
    @classmethod
    def _one_line(cls, value: str | None) -> str | None:
        return None if value is None else _line(value, 200)


def same_password(password: str) -> str:
    """One form (NFKC) for all the ways in which keyboards and systems write the same
    characters: a password typed on another machine is the same password there."""
    return unicodedata.normalize("NFKC", password)


def check_password(password: str, username: str) -> None:
    password = same_password(password)
    if any(unicodedata.category(ch) == "Cs" for ch in password):
        raise Invalid("the password holds something that is not a character", code="password_not_text")
    if len(password) < MIN_PASSWORD:
        raise Invalid(f"a password has at least {MIN_PASSWORD} characters", code="password_too_short")
    if len(password) > MAX_PASSWORD:
        raise Invalid(f"a password has at most {MAX_PASSWORD} characters", code="password_too_long")
    if password.strip().lower() == username:
        raise Invalid("the password must not be the sign-in name", code="password_is_name")


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _AT_ONCE:
        return hashlib.scrypt(same_password(password).encode("utf-8"), salt=salt, n=n, r=r, p=p,
                              dklen=_LENGTH, maxmem=_MAX_MEMORY)


def hashed(password: str) -> str:
    salt = secrets.token_bytes(16)
    return canonical_json({"scheme": "scrypt", "n": _N, "r": _R, "p": _P, "salt": salt.hex(),
                           "hash": _derive(password, salt, _N, _R, _P).hex()})


# What a wrong name is compared with, so that it takes as long as a wrong password.
_NOBODY = hashed(secrets.token_urlsafe(24))


def matches(password: str, stored: str | None) -> bool:
    """Whether ``password`` is the one ``stored`` was made from. Anything about ``stored``
    that is not as this software writes it (an edited registry) matches nothing; with
    ``None`` the work is done all the same and the answer is no."""
    if len(same_password(password)) > MAX_PASSWORD:
        return False
    known = stored is not None
    try:
        found = json.loads(stored if stored is not None else _NOBODY)
        if found["scheme"] != "scrypt" or (found["n"], found["r"], found["p"]) != (_N, _R, _P):
            return False
        salt, expected = bytes.fromhex(found["salt"]), bytes.fromhex(found["hash"])
        if len(salt) != 16 or len(expected) != _LENGTH:
            return False
        return hmac.compare_digest(_derive(password, salt, _N, _R, _P), expected) and known
    except (ValueError, KeyError, TypeError):
        return False


def public(row: sqlite3.Row) -> dict[str, Any]:
    return {"id": row["id"], "username": row["username"], "examiner_name": row["examiner_name"],
            "examiner_id": row["examiner_id"], "organization": row["organization"], "role": row["role"],
            "disabled": bool(row["disabled"]), "must_change_password": bool(row["must_change_password"]),
            "created_at": row["created_at"], "created_by": row["created_by"],
            "updated_at": row["updated_at"]}


def count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])


def listed(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [public(row) for row in conn.execute(f"SELECT {_COLUMNS} FROM accounts ORDER BY username")]


def by_id(conn: sqlite3.Connection, account_id: int) -> dict[str, Any]:
    row = conn.execute(f"SELECT {_COLUMNS} FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if row is None:
        raise NotFound("no such account")
    return public(row)


def _insert(conn: sqlite3.Connection, new: NewAccount, by: Actor, created_by: str,
            must_change: bool, how: str = "") -> dict[str, Any]:
    check_password(new.password, new.username)
    if not new.examiner_name or not new.examiner_id:
        raise Invalid("the examiner's name and identifier are required")
    if new.examiner_id.casefold() in _RESERVED:
        raise Invalid("this examiner identifier is used by the workbench itself")
    password = hashed(new.password)          # before the write transaction: it takes a while
    now = utc_now()
    with tx(conn):
        if created_by == FIRST and count(conn):
            raise Conflict("an account exists already; sign in", code="accounts_exist")
        if count(conn) >= MAX_ACCOUNTS:
            raise Conflict(f"no more than {MAX_ACCOUNTS} accounts are kept", code="too_many_accounts")
        clash = conn.execute("SELECT username = ? AS same_name FROM accounts WHERE username = ?"
                             " OR examiner_id = ? COLLATE NOCASE", (new.username, new.username,
                                                                    new.examiner_id)).fetchone()
        if clash is not None:
            raise Conflict("this sign-in name is taken" if clash["same_name"] else
                           "this examiner identifier belongs to another account",
                           code="account_exists")
        cur = conn.execute(
            "INSERT INTO accounts (username, examiner_name, examiner_id, organization, role, disabled,"
            " must_change_password, password_json, created_at, created_by, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)",
            (new.username, new.examiner_name, new.examiner_id, new.organization, new.role,
             int(must_change), password, now, created_by, now))
        account = by_id(conn, int(cur.lastrowid))
        audit.append(conn, REGISTRY_SCOPE, by, "account.created", object_type="account",
                     object_id=account["id"],
                     payload={**{k: account[k] for k in ("username", "examiner_name", "examiner_id",
                                                         "organization", "role", "created_by")},
                              "must_change_password": must_change,
                              "password_record_sha256": sha256_hex(password),
                              **({"how": how} if how else {})})
    return account


def create_first(conn: sqlite3.Connection, new: NewAccount, how: str = "") -> dict[str, Any]:
    """The first account: an administrator, who chose the password themselves."""
    new = new.model_copy(update={"role": "administrator"})
    return _insert(conn, new, Actor(name=new.examiner_name, id=new.examiner_id), FIRST, False, how)


def create(conn: sqlite3.Connection, new: NewAccount, by: Actor) -> dict[str, Any]:
    """An account made by an administrator. Its password is one the administrator knows,
    so it has to be replaced by its owner before anything else can be done with it."""
    return _insert(conn, new, by, by.id, True)


def _administrators(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM accounts WHERE role = 'administrator'"
                            " AND disabled = 0").fetchone()[0])


def change(conn: sqlite3.Connection, account_id: int, update: AccountChange, by: Actor) -> dict[str, Any]:
    wanted = {name: value for name, value in update.model_dump().items() if value is not None}
    with tx(conn):
        before = by_id(conn, account_id)
        changed = {name: value for name, value in wanted.items() if before[name] != value}
        if not changed:
            return before
        if "examiner_name" in changed and not changed["examiner_name"]:
            raise Invalid("the examiner's name is required")
        loses = before["role"] == "administrator" and not before["disabled"] and (
            changed.get("disabled") is True or changed.get("role") == "examiner")
        if loses and _administrators(conn) <= 1:
            raise Conflict("this is the only administrator; make another one first",
                           code="last_administrator")
        if "disabled" in changed:
            changed["disabled"] = bool(changed["disabled"])
        assignments = ", ".join(f"{name} = ?" for name in ("examiner_name", "organization", "role",
                                                           "disabled") if name in changed)
        values = [int(changed[name]) if name == "disabled" else changed[name]
                  for name in ("examiner_name", "organization", "role", "disabled") if name in changed]
        conn.execute(f"UPDATE accounts SET {assignments}, updated_at = ? WHERE id = ?",
                     (*values, utc_now(), account_id))
        audit.append(conn, REGISTRY_SCOPE, by, "account.changed", object_type="account",
                     object_id=account_id,
                     payload={"username": before["username"], "examiner_id": before["examiner_id"],
                              "before": {name: before[name] for name in changed}, "after": changed})
        return by_id(conn, account_id)


def prepared_password(conn: sqlite3.Connection, account_id: int, password: str) -> str:
    """What will be stored of a new password. It takes a while, so it is done before
    anything is held; ``store_password`` puts it into the account."""
    check_password(password, by_id(conn, account_id)["username"])
    return hashed(password)


def store_password(conn: sqlite3.Connection, account_id: int, stored: str, by: Actor, *,
                   replaces: str | None = None, how: str = "") -> dict[str, Any]:
    """Put a prepared password into the account. ``replaces`` is for the account's own
    choice: what was stored of the current password when it was checked. If the account
    has another one by now, or was disabled, nothing is stored. Without it, it is a
    password somebody else set, which its owner then has to replace."""
    own = replaces is not None
    with tx(conn):
        account = by_id(conn, account_id)
        if own and conn.execute("SELECT 1 FROM accounts WHERE id = ? AND password_json = ? AND disabled = 0",
                                (account_id, replaces)).fetchone() is None:
            raise Conflict("the password or the state of this account was changed meanwhile; "
                           "your new password was not stored", code="account_changed_meanwhile")
        conn.execute("UPDATE accounts SET password_json = ?, must_change_password = ?, updated_at = ?"
                     " WHERE id = ?", (stored, 0 if own else 1, utc_now(), account_id))
        audit.append(conn, REGISTRY_SCOPE, by, "account.password_changed" if own else
                     "account.password_reset", object_type="account", object_id=account_id,
                     payload={"username": account["username"], "examiner_id": account["examiner_id"],
                              "password_record_sha256": sha256_hex(stored), **({"how": how} if how else {})})
        return by_id(conn, account_id)


_LOGGED = ("username", "examiner_name", "examiner_id", "organization", "role")
MAX_PROBLEMS = 20


def compared_with_log(conn: sqlite3.Connection) -> dict[str, Any]:
    """The accounts as they are stored, against what the log says was done to them.

    An account's name, role, state and password are changed only by this software, and
    every change is an entry of the log. A row that says anything else was written by
    something else: an account nobody made, a role nobody gave, a password nobody set
    (the log holds the SHA-256 of what is stored about a password, never the password).
    This shows a change beside the log; whoever can rewrite the whole registry, log
    included, is not caught by it (THREAT_MODEL.md).
    """
    expected: dict[str, dict[str, Any]] = {}
    for entry in conn.execute("SELECT action, object_id, payload_json FROM audit_log WHERE action IN"
                              " ('account.created', 'account.changed', 'account.password_changed',"
                              " 'account.password_reset') ORDER BY seq"):
        try:
            payload = json.loads(entry["payload_json"])
            key = str(entry["object_id"])
            if entry["action"] == "account.created":
                expected[key] = {**{name: payload[name] for name in _LOGGED}, "disabled": False,
                                 "must_change_password": bool(payload["must_change_password"]),
                                 "password": payload["password_record_sha256"]}
            elif entry["action"] == "account.changed":
                expected[key].update(payload["after"])
            else:
                expected[key].update(password=payload["password_record_sha256"],
                                     must_change_password=entry["action"] == "account.password_reset")
        except (ValueError, KeyError, TypeError, AttributeError):
            expected[str(entry["object_id"])] = {}        # an entry this software did not write
    problems: list[dict[str, Any]] = []
    seen = set()
    for row in conn.execute("SELECT * FROM accounts ORDER BY id"):
        key = str(row["id"])
        seen.add(key)
        said = expected.get(key)
        stored = {**{name: row[name] for name in _LOGGED}, "disabled": bool(row["disabled"]),
                  "must_change_password": bool(row["must_change_password"]),
                  "password": sha256_hex(row["password_json"])}
        if said is None:
            problems.append({"account": row["username"], "problem": "an account the log does not know"})
        elif said != stored:
            differs = sorted(name for name in {*stored, *said} if said.get(name) != stored.get(name))
            problems.append({"account": row["username"], "problem": "differs from what the log says in: "
                             + ", ".join(differs)})
    problems += [{"account": said.get("username", key), "problem": "in the log, and not among the accounts"}
                 for key, said in expected.items() if key not in seen]
    return {"ok": not problems, "accounts": len(seen), "problems": problems[:MAX_PROBLEMS],
            "problems_at_least": len(problems) > MAX_PROBLEMS}


def checked(conn: sqlite3.Connection, name: str | None, password: str) -> sqlite3.Row | None:
    """The account's row, if the name (as ``sign_in_name`` gives it) and the password are
    those of one that is not disabled. The same work is done for a name that no account
    has. The row says what was the case when it was read: ``unchanged`` asks again."""
    row = conn.execute("SELECT * FROM accounts WHERE username = ?", (name,)).fetchone()
    right = matches(password, row["password_json"] if row is not None else None)
    return row if row is not None and right and not row["disabled"] else None


def unchanged(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any] | None:
    """The account as it is now, if it is still one that may sign in with the password
    that was checked against ``row``."""
    now = conn.execute("SELECT * FROM accounts WHERE id = ? AND disabled = 0 AND password_json = ?",
                       (row["id"], row["password_json"])).fetchone()
    return None if now is None else public(now)


def known(conn: sqlite3.Connection, name: str | None) -> bool:
    return conn.execute("SELECT 1 FROM accounts WHERE username = ?", (name,)).fetchone() is not None
