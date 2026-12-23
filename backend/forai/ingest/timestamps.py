"""Deterministic timestamp normalisation.

Rules (see docs/USER_GUIDE.md, "Timestamps"):
* A value with an explicit UTC designator or numeric offset is converted to UTC.
* A value without one is converted using the zone the examiner declared for the dataset
  (status ``assumed_tz``) or, if declared unknown, kept as written and treated as UTC for
  ordering only (status ``unknown_tz``).
* Numeric epochs are interpreted only for fields mapped as timestamps.
* Anything ambiguous or unrecognised is left unnormalised. Nothing is guessed: a local
  time that occurs twice or not at all because of a daylight-saving change gets status
  ``ambiguous`` and no UTC value, with the candidates named in a warning.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, field_validator

from forai.util import format_utc

EpochMode = Literal["auto", "seconds", "milliseconds", "microseconds", "nanoseconds",
                    "webkit", "cocoa", "filetime", "none"]


class TimestampOptions(BaseModel):
    timezone: str = "unknown"  # "unknown", "UTC" or an IANA zone name
    date_order: Literal["auto", "MDY", "DMY"] = "auto"
    epoch: EpochMode = "auto"

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        value = value.strip() or "unknown"
        if value.lower() == "unknown":
            return "unknown"
        if value.upper() == "UTC":
            return "UTC"
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            raise ValueError(f"unknown time zone {value!r}") from exc
        return value


@dataclass
class ParsedTimestamp:
    original: str
    utc: str | None = None
    status: str = "absent"
    tz: str | None = None
    precision: str | None = None
    warnings: list[str] = field(default_factory=list)


_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
# Whole month and weekday names or their usual abbreviations only: "Marble 1, 2024" is
# not a date in March.
_MON = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
        r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])\.?")
_WEEKDAY = re.compile(r"^(?:mon|tue(?:s)?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?"
                      r"(?![a-z])\.?,?\s+", re.I)
_DATE_YMD = re.compile(r"^(\d{4})([-/.])(\d{1,2})\2(\d{1,2})")
_DATE_XXY = re.compile(r"^(\d{1,2})([-/.])(\d{1,2})\2(\d{4})")
_DATE_DMONY = re.compile(rf"^(\d{{1,2}})(?:st|nd|rd|th)?[\s-]+{_MON},?[\s-]+(\d{{4}})", re.I)
_DATE_MONDY = re.compile(rf"^{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})", re.I)
_BASIC = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})")
_TIME = re.compile(
    r"^(?:[T\s,]+|\s+at\s+)(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,9}))?)?\s*"
    r"(am|pm|a\.m\.|p\.m\.)?",
    re.I,
)
_TZ = re.compile(r"^\(?\s*(?:(z|utc|gmt)\s*)?([+-]\d{1,2}(?::?\d{2})?)?\s*\)?$", re.I)
_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?$")

_WEBKIT_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)
_COCOA_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)
_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_PLAUSIBLE = (datetime(1990, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC))


_fmt = format_utc


def _epoch(text: str, mode: str, result: ParsedTimestamp) -> ParsedTimestamp:
    if mode == "none":
        result.status = "unparsed"
        return result
    try:
        number = float(text)
        whole = text.lstrip("-").split(".")[0]
        if mode == "auto":
            unit = {10: "seconds", 13: "milliseconds", 16: "microseconds",
                    19: "nanoseconds"}.get(len(whole))
            if unit is None:
                result.status = "ambiguous"
                result.warnings.append("numeric value is not a recognisable epoch")
                return result
        else:
            unit = mode
        integer = int(whole) * (-1 if text.startswith("-") else 1)
        if unit == "seconds":
            dt = _UNIX_EPOCH + timedelta(seconds=number)
        elif unit == "milliseconds":
            dt = _UNIX_EPOCH + timedelta(milliseconds=number)
        elif unit == "microseconds":
            dt = _UNIX_EPOCH + timedelta(microseconds=integer)
        elif unit == "nanoseconds":
            dt = _UNIX_EPOCH + timedelta(microseconds=integer // 1000)
        elif unit == "webkit":
            dt = _WEBKIT_EPOCH + timedelta(microseconds=integer)
        elif unit == "cocoa":
            dt = _COCOA_EPOCH + timedelta(seconds=number)
        elif unit == "filetime":
            dt = _WEBKIT_EPOCH + timedelta(microseconds=integer // 10)
        else:  # pragma: no cover - guarded by the Literal type
            raise ValueError(unit)
    except (ValueError, OverflowError):
        result.status = "unparsed"
        return result
    if mode == "auto" and not (_PLAUSIBLE[0] <= dt < _PLAUSIBLE[1]):
        result.status = "ambiguous"
        result.warnings.append("numeric value outside the plausible epoch range")
        return result
    result.utc = _fmt(dt)
    result.status = "explicit_offset"
    result.tz = f"UTC (epoch {unit}" + (", unit inferred from the number of digits)"
                                        if mode == "auto" else ")")
    result.precision = "second" if unit in ("seconds", "cocoa") and "." not in text else "subsecond"
    return result


def parse_timestamp(value: str | None, options: TimestampOptions) -> ParsedTimestamp:
    if value is None or not str(value).strip():
        return ParsedTimestamp(original="" if value is None else str(value))
    original = str(value)
    result = ParsedTimestamp(original=original)
    text = original.strip()

    if _NUMBER.match(text):
        return _epoch(text, options.epoch, result)

    text = _WEEKDAY.sub("", text)
    year = month = day = None
    hour = minute = second = micro = 0
    has_time = False
    subsecond = False
    has_seconds = True
    iso_separator = True

    if m := _BASIC.match(text):
        year, month, day, hour, minute, second = (int(g) for g in m.groups())
        has_time = True
        rest = text[m.end():]
    else:
        if m := _DATE_YMD.match(text):
            year, month, day = int(m.group(1)), int(m.group(3)), int(m.group(4))
        elif m := _DATE_XXY.match(text):
            a, b, year = int(m.group(1)), int(m.group(3)), int(m.group(4))
            order = options.date_order
            if order == "auto":
                if a > 12 >= b:
                    order = "DMY"
                elif b > 12 >= a:
                    order = "MDY"
                elif a == b:
                    order = "MDY"
                else:
                    result.status = "ambiguous"
                    result.warnings.append("day/month order is ambiguous; set the date order")
                    return result
            month, day = (a, b) if order == "MDY" else (b, a)
        elif m := _DATE_DMONY.match(text):
            day, month, year = int(m.group(1)), _MONTHS[m.group(2)[:3].lower()], int(m.group(3))
        elif m := _DATE_MONDY.match(text):
            month, day, year = _MONTHS[m.group(1)[:3].lower()], int(m.group(2)), int(m.group(3))
        else:
            result.status = "unparsed"
            return result
        rest = text[m.end():]
        if t := _TIME.match(rest):
            has_time = True
            has_seconds = t.group(3) is not None
            iso_separator = rest[:1] in ("T", "t")
            hour, minute = int(t.group(1)), int(t.group(2))
            second = int(t.group(3) or 0)
            if t.group(4):
                subsecond = True
                micro = int(t.group(4)[:6].ljust(6, "0"))
            meridiem = (t.group(5) or "").lower().replace(".", "")
            if meridiem:
                if not 1 <= hour <= 12:
                    result.status = "unparsed"
                    return result
                hour = (hour % 12) + (12 if meridiem == "pm" else 0)
            rest = rest[t.end():]

    rest = rest.strip()
    offset: timezone | None = None
    if rest:
        z = _TZ.match(rest)
        if not z or not has_time or not (z.group(1) or z.group(2)):
            # Trailing text we do not interpret (for example a zone abbreviation such as
            # "EST", which is not unique). Leave the value unnormalised.
            result.status = "ambiguous" if has_time else "unparsed"
            result.warnings.append(f"unrecognised trailing text {rest!r}")
            return result
        if z.group(2):
            digits = z.group(2)[1:].replace(":", "")
            hh = int(digits[:-2]) if len(digits) > 2 else int(digits)
            mm = int(digits[-2:]) if len(digits) > 2 else 0
            negative = z.group(2)[0] == "-"
            # Real offsets run from -12:00 to +14:00.
            if mm > 59 or hh * 60 + mm > (12 if negative else 14) * 60:
                result.status = "unparsed"
                return result
            if negative and ":" in z.group(2) and not has_seconds and not iso_separator:
                # "10:30-12:00" after a space: a range of times just as likely as an offset.
                result.status = "ambiguous"
                result.warnings.append(f"{rest!r} could be a UTC offset or the end of a time "
                                       "range; left as written")
                return result
            delta = timedelta(hours=hh, minutes=mm)
            offset = timezone(-delta if negative else delta)
        else:
            offset = UTC

    try:
        naive = datetime(year, month, day, hour, minute, second, micro)
    except (ValueError, TypeError):
        result.status = "unparsed"
        return result

    result.precision = ("subsecond" if subsecond else "second" if has_seconds else "minute") \
        if has_time else "date"
    try:
        if offset is not None:
            result.utc = _fmt(naive.replace(tzinfo=offset))
            result.status = "explicit_offset"
            result.tz = "UTC" if offset is UTC else str(offset)
        elif options.timezone == "unknown":
            result.utc = _fmt(naive.replace(tzinfo=UTC))
            result.status = "unknown_tz"
        else:
            zone = UTC if options.timezone == "UTC" else ZoneInfo(options.timezone)
            local = naive.replace(tzinfo=zone)
            later = local.replace(fold=1)
            if zone is not UTC and local.utcoffset() != later.utcoffset():
                # The clocks changed around this local time, so it names two instants or
                # none. Choosing one would be inventing a timestamp.
                first, second = sorted((_fmt(local), _fmt(later)))
                exists = local.astimezone(UTC).astimezone(zone).replace(tzinfo=None) == naive
                result.status = "ambiguous"
                result.tz = options.timezone
                result.warnings.append(
                    (f"this local time occurs twice in {options.timezone} (clocks set back): "
                     if exists else
                     f"this local time does not exist in {options.timezone} (clocks set forward): ")
                    + f"it could mean {first} or {second}; left as written")
                return result
            result.utc = _fmt(local)
            result.status = "assumed_tz"
            result.tz = options.timezone
    except (OverflowError, ValueError):
        result.utc = None
        result.status = "unparsed"
    return result
