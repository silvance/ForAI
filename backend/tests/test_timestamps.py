from __future__ import annotations

import pytest

from forai.ingest.timestamps import TimestampOptions, parse_timestamp

UNKNOWN = TimestampOptions()
NY = TimestampOptions(timezone="America/New_York")


@pytest.mark.parametrize(("text", "utc", "status"), [
    ("2025-03-14T13:00:00Z", "2025-03-14T13:00:00.000000Z", "explicit_offset"),
    ("2025-03-14 13:00:00+02:00", "2025-03-14T11:00:00.000000Z", "explicit_offset"),
    ("2025-03-14T19:02:11-0400", "2025-03-14T23:02:11.000000Z", "explicit_offset"),
    ("2025-03-14 13:00:00.123456789 UTC", "2025-03-14T13:00:00.123456Z", "explicit_offset"),
    ("2025-03-14 13:00:00 (UTC+5)", "2025-03-14T08:00:00.000000Z", "explicit_offset"),
    ("14 Mar 2025 21:14:05 GMT", "2025-03-14T21:14:05.000000Z", "explicit_offset"),
    ("Fri, March 14, 2025 9:14 PM", "2025-03-14T21:14:00.000000Z", "unknown_tz"),
    ("20250314T131500Z", "2025-03-14T13:15:00.000000Z", "explicit_offset"),
    ("1741957200", "2025-03-14T13:00:00.000000Z", "explicit_offset"),
    ("1741957200123", "2025-03-14T13:00:00.123000Z", "explicit_offset"),
])
def test_recognised_forms(text: str, utc: str, status: str) -> None:
    parsed = parse_timestamp(text, UNKNOWN)
    assert (parsed.utc, parsed.status) == (utc, status)
    assert parsed.original == text


def test_naive_values_follow_the_declared_zone() -> None:
    parsed = parse_timestamp("2025-03-14 21:14:00", NY)
    assert parsed.utc == "2025-03-15T01:14:00.000000Z"
    assert (parsed.status, parsed.tz) == ("assumed_tz", "America/New_York")
    unknown = parse_timestamp("2025-03-14 21:14:00", UNKNOWN)
    assert unknown.utc == "2025-03-14T21:14:00.000000Z" and unknown.status == "unknown_tz"


def test_dst_ambiguity_is_reported() -> None:
    parsed = parse_timestamp("2025-11-02 01:30:00", NY)
    assert parsed.status == "assumed_tz" and any("DST" in w for w in parsed.warnings)


def test_day_month_ambiguity_is_never_guessed() -> None:
    assert parse_timestamp("03/04/2025 10:00:00", UNKNOWN).status == "ambiguous"
    assert parse_timestamp("03/04/2025 10:00:00", UNKNOWN).utc is None
    assert parse_timestamp("14/03/2025 19:02:00", UNKNOWN).utc.startswith("2025-03-14T19:02")
    assert parse_timestamp("03/14/2025 19:02:00", UNKNOWN).utc.startswith("2025-03-14T19:02")
    dmy = TimestampOptions(date_order="DMY")
    assert parse_timestamp("03/04/2025 10:00:00", dmy).utc.startswith("2025-04-03T10:00")
    mdy = TimestampOptions(date_order="MDY")
    assert parse_timestamp("03/04/2025 10:00:00", mdy).utc.startswith("2025-03-04T10:00")


@pytest.mark.parametrize("text", ["14/03/2025 25:61", "not a date", "2025-13-40", "yesterday",
                                  "2025-03-14 10:00:00 EST", "12", "99999999999999999999999"])
def test_unusable_values_are_left_unnormalised(text: str) -> None:
    parsed = parse_timestamp(text, UNKNOWN)
    assert parsed.utc is None and parsed.status in ("unparsed", "ambiguous")
    assert parsed.original == text


def test_absent_and_date_only() -> None:
    assert parse_timestamp("", UNKNOWN).status == "absent"
    assert parse_timestamp(None, UNKNOWN).status == "absent"
    day = parse_timestamp("2025-03-14", UNKNOWN)
    assert day.precision == "date" and day.utc == "2025-03-14T00:00:00.000000Z"


def test_explicit_epoch_modes() -> None:
    webkit = parse_timestamp("13386430800000000", TimestampOptions(epoch="webkit"))
    assert webkit.utc == "2025-03-14T13:00:00.000000Z"
    cocoa = parse_timestamp("763650000", TimestampOptions(epoch="cocoa"))
    assert cocoa.utc == "2025-03-14T13:00:00.000000Z"
    filetime = parse_timestamp("133864308000000000", TimestampOptions(epoch="filetime"))
    assert filetime.utc == "2025-03-14T13:00:00.000000Z"
    assert parse_timestamp("1741957200", TimestampOptions(epoch="none")).utc is None


def test_invalid_zone_is_rejected() -> None:
    with pytest.raises(ValueError):
        TimestampOptions(timezone="Mars/Olympus_Mons")
