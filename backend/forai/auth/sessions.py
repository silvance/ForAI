"""Sessions and the slowing of failed sign-ins. Held in memory: a restart of the server
signs everyone out, and no token is ever written to a disk.

A session is found by the SHA-256 of its token, so that the tokens themselves are not
kept; the token is 32 random bytes and travels only in a cookie that scripts cannot read.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

MAX_SESSIONS = 2000           # in all; the oldest ends when one more begins
MAX_PER_ACCOUNT = 10
COOKIE = "forai_session"
# Failed sign-ins: the first FREE in WINDOW seconds cost nothing; each further one closes
# the name (and the address it came from) for twice as long as the one before.
# An attempt that is still being compared counts as one that may fail, so that many at
# once are looked at no more often than the same ones one after another.
FREE = 5
WINDOW = 15 * 60
FIRST_WAIT = 30
LONGEST_WAIT = 15 * 60
_MAX_KEYS = 20_000


class _Opening:
    """An opening of a case that is being written to its log."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.error: BaseException | None = None


@dataclass
class Session:
    account_id: int
    username: str
    examiner_name: str
    examiner_id: str
    organization: str
    role: str
    must_change_password: bool
    address: str
    began: float
    seen: float
    running: int = 0              # requests in progress that count as use
    cases: set[str] = field(default_factory=set)     # whose opening is in the case's log
    opening: dict[str, _Opening] = field(default_factory=dict)

    def public(self) -> dict[str, Any]:
        return {"id": self.account_id, "username": self.username, "examiner_name": self.examiner_name,
                "examiner_id": self.examiner_id, "organization": self.organization, "role": self.role}


def _key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", errors="replace")).hexdigest()


class Sessions:
    def __init__(self, idle_seconds: float, longest_seconds: float,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.idle, self.longest, self._clock = idle_seconds, longest_seconds, clock
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}

    def _alive(self, session: Session, now: float) -> bool:
        used = session.running > 0 or now - session.seen <= self.idle
        return used and now - session.began <= self.longest

    def begin(self, account: dict[str, Any], address: str) -> str:
        token = secrets.token_urlsafe(32)
        now = self._clock()
        session = Session(account["id"], account["username"], account["examiner_name"],
                          account["examiner_id"], account["organization"], account["role"],
                          bool(account["must_change_password"]), address, now, now)
        with self._lock:
            for key in [k for k, s in self._sessions.items() if not self._alive(s, now)]:
                del self._sessions[key]
            own = [k for k, s in self._sessions.items() if s.account_id == session.account_id]
            for key in own[:max(0, len(own) - MAX_PER_ACCOUNT + 1)]:
                del self._sessions[key]
            while len(self._sessions) >= MAX_SESSIONS:
                del self._sessions[next(iter(self._sessions))]
            self._sessions[_key(token)] = session
        return token

    def find(self, token: str | None, *, used: bool = True, running: bool = False) -> Session | None:
        """The session of a token, if it has not ended. Using it keeps it from idling out;
        ``used=False`` is for what an open page asks by itself, which is nobody's use.
        ``running`` says that a request in it begins now, during which the session does
        not idle out (a long upload, an answer being written); it is over with
        ``finished``. The longest time of a session applies all the same."""
        if not token or len(token) > 200:
            return None
        now = self._clock()
        with self._lock:
            session = self._sessions.get(_key(token))
            if session is None:
                return None
            if not self._alive(session, now):
                del self._sessions[_key(token)]
                return None
            if used:
                session.seen = now
                session.running += int(running)
            return session

    def finished(self, session: Session) -> None:
        """A request that ``find`` counted as running is over; its end is use, too."""
        with self._lock:
            session.running -= 1
            session.seen = self._clock()

    def end(self, session: Session) -> bool:
        """End this session; whether it had not ended already."""
        with self._lock:
            for key in [k for k, s in self._sessions.items() if s is session]:
                del self._sessions[key]
                return True
        return False

    def end_account(self, account_id: int, keep: Session | None = None) -> int:
        """End the sessions of an account (all but ``keep``); how many were ended."""
        with self._lock:
            gone = [k for k, s in self._sessions.items() if s.account_id == account_id and s is not keep]
            for key in gone:
                del self._sessions[key]
        return len(gone)

    def update_account(self, account: dict[str, Any]) -> None:
        """What a session says of its account, after an administrator changed the account."""
        with self._lock:
            for session in self._sessions.values():
                if session.account_id == account["id"]:
                    session.examiner_name = account["examiner_name"]
                    session.organization = account["organization"]
                    session.role = account["role"]
                    session.must_change_password = bool(account["must_change_password"])

    def open_case(self, session: Session, case_uuid: str, log: Callable[[], None]) -> None:
        """Have the first opening of a case in this session logged with ``log``. Returns
        only when the entry is written: requests that arrive meanwhile wait for it, and
        when it cannot be written they fail as the first one does."""
        with self._lock:
            if case_uuid in session.cases:
                return
            opening = session.opening.get(case_uuid)
            first = opening is None
            if opening is None:
                opening = session.opening[case_uuid] = _Opening()
        if not first:
            opening.done.wait()
            if opening.error is not None:
                raise opening.error
            return
        try:
            log()
            with self._lock:
                session.cases.add(case_uuid)
        except BaseException as exc:
            opening.error = exc
            raise
        finally:
            with self._lock:
                del session.opening[case_uuid]
            opening.done.set()

    def forget_case(self, case_uuid: str) -> None:
        """A case was deleted: opening one restored from an archive is a new opening."""
        with self._lock:
            for session in self._sessions.values():
                session.cases.discard(case_uuid)

    def active(self) -> int:
        now = self._clock()
        with self._lock:
            return sum(1 for s in self._sessions.values() if self._alive(s, now))


class Throttle:
    """Failed sign-ins, by sign-in name and by the address they came from.

    ``reserve`` before a password is compared, then ``failed`` or ``succeeded``, and
    ``release`` in any case.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._failed: dict[tuple[str, str], list[float]] = {}     # key -> times of failures
        self._closed: dict[tuple[str, str], tuple[float, int]] = {}  # key -> (until, how often closed)
        self._running: dict[tuple[str, str], int] = {}            # key -> attempts being compared

    def _recent(self, key: tuple[str, str], now: float) -> list[float]:
        return [t for t in self._failed.get(key, []) if now - t <= WINDOW]

    def reserve(self, *keys: tuple[str, str]) -> int:
        """0: the attempt may be compared, and counts from now until ``release``.
        Otherwise nothing is reserved, and it is the seconds after which to try again."""
        now = self._clock()
        with self._lock:
            until = max((self._closed[key][0] for key in keys if key in self._closed), default=0.0)
            if until > now:
                return int(until - now + 0.999)
            for key in keys:
                running = self._running.get(key, 0)
                if running and running + len(self._recent(key, now)) > FREE:
                    return 1        # those in progress decide whether the key is closed
            for key in keys:
                self._running[key] = self._running.get(key, 0) + 1
        return 0

    def release(self, *keys: tuple[str, str]) -> None:
        with self._lock:
            for key in keys:
                self._running[key] -= 1
                if not self._running[key]:
                    del self._running[key]

    def failed(self, *keys: tuple[str, str]) -> int:
        """Note a failed sign-in; the seconds for which the keys are now closed (0: not)."""
        now = self._clock()
        longest = 0.0
        with self._lock:
            self._forget_old(now)
            for key in keys:
                times = [*self._recent(key, now), now]
                self._failed[key] = times
                if len(times) > FREE:
                    count = self._closed.get(key, (0.0, 0))[1] + 1
                    span = min(LONGEST_WAIT, FIRST_WAIT * 2 ** (count - 1))
                    self._closed[key] = (now + span, count)
                    longest = max(longest, span)
        return int(longest)

    def _quiet(self, key: tuple[str, str], now: float) -> bool:
        """Whether nothing failed for a whole window, after the last closure ended."""
        last = max(self._closed.get(key, (0.0, 0))[0], *self._failed.get(key, [0.0]))
        return now - last > WINDOW

    def _forget_old(self, now: float) -> None:
        for key in [k for k in {*self._closed, *self._failed} if self._quiet(k, now)]:
            self._closed.pop(key, None)
            self._failed.pop(key, None)
        if len(self._failed) > _MAX_KEYS:
            # Under a flood of names: what is closed stays closed.
            self._failed.clear()

    def succeeded(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._failed.pop(key, None)
            self._closed.pop(key, None)
