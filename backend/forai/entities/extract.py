"""Deterministic identifier extraction: fixed patterns over a record's stored text.

The same text always gives the same mentions. Bump ``EXTRACTOR_VERSION`` whenever the
output for some input would change; the job then discards what an older version found and
starts again.

What a pattern finds is a *string of a certain shape*, not a fact: "10.2.0.1" may be a
software version, thirty-two hexadecimal digits need not be a digest, and a telephone
number written without ``+`` or separators is not recognised at all. Normalisation only
removes differences that cannot matter (letter case of a host name, separators inside a
number). It never decides that two different strings are the same thing: "+1 555 0100"
and "555 0100" stay two identifiers until the examiner groups them.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass

EXTRACTOR_VERSION = "1"

KINDS = ("email", "phone", "url", "domain", "ipv4", "ipv6", "mac", "hex_digest")
# Kinds a model may suggest (forai/entities/names.py). Never produced by a pattern.
INFERRED_KINDS = ("person_name", "organisation", "place")
ALL_KINDS = KINDS + INFERRED_KINDS

MAX_MENTIONS_PER_RECORD = 5000
_MAX_VALUE = 2000


@dataclass(frozen=True)
class Mention:
    kind: str
    value: str
    start: int
    end: int
    raw: str


_HOST = r"(?:[A-Za-z0-9\u00a1-\uffff](?:[A-Za-z0-9\u00a1-\uffff\-]{0,61}[A-Za-z0-9\u00a1-\uffff])?\.)+" \
        r"(?:[A-Za-z\u00a1-\uffff]{2,24}|xn--[A-Za-z0-9\-]{2,59})"
_EMAIL = re.compile(
    r"(?<![\w.%+\-])([\w%+\-][\w.%+\-]{0,63})@(" + _HOST + r")(?![\w\-])")
# Square brackets end a URL (they usually enclose it) except around an IPv6 host.
_URL_CHAR = r"[^\s<>\"'`{}|\\^\[\]\u2028\u2029]"
_URL = re.compile(r"(?<![A-Za-z0-9+.\-])(https?|ftp)://((?:[^\s<>\"'`{}|\\^\[\]@/?#\u2028\u2029]{1,200}@)?"
                  r"(?:\[[0-9A-Fa-f:.]{2,45}\])?" + _URL_CHAR + r"{0,2000})", re.I)
_WWW = re.compile(r"(?<![A-Za-z0-9@./\-])(www\." + _HOST + r")(?![A-Za-z0-9\-])", re.I)
_IPV4 = re.compile(r"(?<![0-9A-Za-z.])((?:[0-9]{1,3}\.){3}[0-9]{1,3})(?![0-9A-Za-z]|\.[0-9])")
_IPV6 = re.compile(r"(?<![0-9A-Za-z:.])([0-9A-Fa-f:]{2,45}(?:(?:[0-9]{1,3}\.){3}[0-9]{1,3})?)"
                   r"(?![0-9A-Za-z:])")
_MAC = re.compile(r"(?<![0-9A-Za-z:\-])((?:[0-9A-Fa-f]{2}([:\-]))(?:[0-9A-Fa-f]{2}\2){4}[0-9A-Fa-f]{2})"
                  r"(?![0-9A-Za-z:\-])")
_HEX = re.compile(r"(?<![0-9A-Za-z])([0-9A-Fa-f]{32}|[0-9A-Fa-f]{40}|[0-9A-Fa-f]{64})(?![0-9A-Za-z])")
# With a plus sign (or 00) the digits may be grouped freely; without one only the
# three-three-four grouping with separators is taken, because any other run of digits is
# as likely to be a reference number.
_PHONE_INTL = re.compile(r"(?<![0-9A-Za-z+])(\+[0-9](?:[ \u00a0.\-/]?\(?[0-9]\)?){6,16})(?![0-9A-Za-z])")
_PHONE_00 = re.compile(r"(?<![0-9A-Za-z+.,])(00[1-9][0-9]{0,2}(?:[ \u00a0.\-/]\(?[0-9]{1,6}\)?){2,6})"
                       r"(?![0-9A-Za-z])")
_PHONE_NANP = re.compile(r"(?<![0-9A-Za-z+.\-])(\(?[2-9][0-9]{2}\)?[ \u00a0.\-][0-9]{3}[ .\-][0-9]{4})"
                         r"(?![0-9A-Za-z]|[.\-][0-9])")
_TRAILING = ".,;:!?*'\"”’»›"
# What a text has to hold for the pattern of that name to find anything in it: the pattern
# is not asked where it is missing (most records hold no address of any kind, and a pattern
# reads a text to its end to find that out). The characters are ones the pattern names
# itself; ``tests/test_entities.py`` compares with every pattern asked every time.
# (An IPv4 address holds the dot three times.)
_HOLDS = {"url": "://", "www": "www.", "email": "@", "phone": "+", "phone_00": "00", "ipv4": "."}


def _trim_url(rest: str) -> str:
    """Cut what is almost always sentence punctuation after a URL, not part of it."""
    while rest:
        last = rest[-1]
        if last in _TRAILING:
            rest = rest[:-1]
        elif last == ")" and rest.count("(") < rest.count(")"):
            rest = rest[:-1]
        else:
            break
    return rest


def _ipv4(text: str) -> str | None:
    parts = text.split(".")
    if any(len(p) > 1 and p[0] == "0" for p in parts) or any(int(p) > 255 for p in parts):
        return None
    return text


def _ipv6(text: str) -> str | None:
    colons = text.count(":")
    if colons < 2 or ":::" in text:
        return None
    # An address is eight groups, or seven and four numbers with dots, or it leaves groups
    # out with "::". Anything else is refused here and not by ``ipaddress``, which says no
    # with an exception: a time of day ("10:22:01") stands in nearly every record.
    if colons < 6 and "::" not in text:
        return None
    # Two words of the letters a-f around "::" are valid notation and almost never an address.
    if colons < 4 and not any(ch.isdigit() for ch in text):
        return None
    try:
        return ipaddress.IPv6Address(text).compressed
    except ValueError:
        return None


def _host_mentions(host: str, start: int) -> list[Mention]:
    """The host part of a URL or an address as its own identifier."""
    name = host.rstrip(".")
    if not name:
        return []
    if name.startswith("[") and name.endswith("]"):
        value = _ipv6(name[1:-1])
        return [Mention("ipv6", value, start + 1, start + len(name) - 1, name[1:-1])] if value else []
    if re.fullmatch(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}", name):
        value = _ipv4(name)
        return [Mention("ipv4", value, start, start + len(name), name)] if value else []
    if re.fullmatch(_HOST, name):
        return [Mention("domain", name.lower(), start, start + len(name), name)]
    return []


def extract(text: str) -> tuple[list[Mention], bool]:
    """Mentions in ``text`` in order of position, and whether the per-record limit cut them."""
    found: dict[tuple[str, int, int], Mention] = {}

    def add(mention: Mention) -> None:
        if len(mention.value) <= _MAX_VALUE:
            found.setdefault((mention.kind, mention.start, mention.end), mention)

    for m in _URL.finditer(text) if _HOLDS["url"] in text else ():
        rest = _trim_url(m.group(2))
        if not rest:
            continue
        raw = text[m.start():m.start(2) + len(rest)]
        authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
        host = authority.rsplit("@", 1)[-1]
        host_start = m.start(2) + len(authority) - len(host)
        if not host.startswith("["):
            host = host.split(":", 1)[0]
        else:
            host = host[:host.find("]") + 1] if "]" in host else host
        if not host:
            continue
        add(Mention("url", m.group(1).lower() + "://" + authority.lower() + rest[len(authority):],
                    m.start(), m.start() + len(raw), raw))
        for mention in _host_mentions(host, host_start):
            add(mention)
    for m in _WWW.finditer(text) if _HOLDS["www"] in text.lower() else ():
        for mention in _host_mentions(m.group(1), m.start(1)):
            add(mention)
    for m in _EMAIL.finditer(text) if _HOLDS["email"] in text else ():
        local, host = m.group(1), m.group(2)
        if local.endswith(".") or ".." in local:
            continue
        add(Mention("email", f"{local}@{host}".lower(), m.start(), m.end(), m.group(0)))
        for mention in _host_mentions(host, m.start(2)):
            add(mention)
    for m in _IPV4.finditer(text) if text.count(_HOLDS["ipv4"]) >= 3 else ():
        if value := _ipv4(m.group(1)):
            add(Mention("ipv4", value, m.start(1), m.end(1), m.group(1)))
    for m in _MAC.finditer(text):
        add(Mention("mac", m.group(1).lower().replace("-", ":"), m.start(1), m.end(1), m.group(1)))
    for m in _IPV6.finditer(text):
        if value := _ipv6(m.group(1)):
            add(Mention("ipv6", value, m.start(1), m.end(1), m.group(1)))
    for m in _HEX.finditer(text):
        add(Mention("hex_digest", m.group(1).lower(), m.start(1), m.end(1), m.group(1)))
    phones: list[Mention] = []
    for pattern in (_PHONE_INTL, _PHONE_00, _PHONE_NANP):
        if pattern is _PHONE_INTL and _HOLDS["phone"] not in text \
                or pattern is _PHONE_00 and _HOLDS["phone_00"] not in text:
            continue
        for m in pattern.finditer(text):
            raw = m.group(1)
            digits = re.sub(r"[^0-9]", "", raw)
            if not 7 <= len(digits) <= 15:
                continue
            # A number written inside a longer one ("+1 (555) 010-0199") is that longer number.
            if any(p.start <= m.start(1) and m.end(1) <= p.end for p in phones):
                continue
            phones.append(Mention("phone", ("+" if raw.startswith("+") else "") + digits,
                                  m.start(1), m.end(1), raw))
    for mention in phones:
        add(mention)

    ordered = sorted(found.values(), key=lambda mention: (mention.start, mention.end, mention.kind))
    capped = len(ordered) > MAX_MENTIONS_PER_RECORD
    return ordered[:MAX_MENTIONS_PER_RECORD], capped
