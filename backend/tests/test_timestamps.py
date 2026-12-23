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


def test_local_times_that_occur_twice_or_never_are_not_given_a_utc_value() -> None:
    twice = parse_timestamp("2025-11-02 01:30:00", NY)
    assert (twice.status, twice.utc, twice.tz) == ("ambiguous", None, "America/New_York")
    assert "occurs twice" in twice.warnings[0]
    assert "2025-11-02T05:30:00.000000Z or 2025-11-02T06:30:00.000000Z" in twice.warnings[0]
    never = parse_timestamp("2024-03-10 02:30:00", NY)
    assert (never.status, never.utc) == ("ambiguous", None) and "does not exist" in never.warnings[0]
    # A date alone means local midnight, which can be skipped too.
    midnight = parse_timestamp("2018-11-04", TimestampOptions(timezone="America/Sao_Paulo"))
    assert (midnight.status, midnight.utc, midnight.precision) == ("ambiguous", None, "date")
    # An explicit offset settles it, and the hours either side are unaffected.
    assert parse_timestamp("2025-11-02 01:30:00-04:00", NY).utc == "2025-11-02T05:30:00.000000Z"
    assert parse_timestamp("2025-11-02 00:59:59", NY).status == "assumed_tz"
    assert parse_timestamp("2025-11-02 02:00:00", NY).utc == "2025-11-02T07:00:00.000000Z"


def test_years_before_1000_keep_four_digits_so_text_order_is_time_order() -> None:
    early = parse_timestamp("0999-06-01 00:00:00", UNKNOWN)
    assert early.utc == "0999-06-01T00:00:00.000000Z" and early.utc < "2024-01-01"
    assert parse_timestamp("0001-01-01T00:00:00Z", UNKNOWN).utc == "0001-01-01T00:00:00.000000Z"


def test_offsets_ranges_and_month_names_are_read_strictly() -> None:
    # A time range is not an offset.
    span = parse_timestamp("2024-01-15 10:30-12:00", UNKNOWN)
    assert (span.status, span.utc) == ("ambiguous", None) and "time range" in span.warnings[0]
    assert parse_timestamp("2024-01-15T10:30-05:00", UNKNOWN).utc == "2024-01-15T15:30:00.000000Z"
    assert parse_timestamp("2024-01-15 10:30:00-05:00", UNKNOWN).utc == "2024-01-15T15:30:00.000000Z"
    # Offsets that no place on Earth uses are not offsets.
    for text in ("2024-01-15 10:30:00+14:59", "2024-01-15 10:30:00-1400", "2024-01-15 10:30:00+15"):
        assert parse_timestamp(text, UNKNOWN).status == "unparsed", text
    assert parse_timestamp("2024-01-15 10:30:00+14:00", UNKNOWN).status == "explicit_offset"
    assert parse_timestamp("2024-01-15 10:30:00-12:00", UNKNOWN).status == "explicit_offset"
    # Only real month and weekday names.
    for text in ("Marble 1, 2024 10:00", "1 Junk 2024", "Decade 5, 2024", "Monster, 4 March 2024"):
        assert parse_timestamp(text, UNKNOWN).status == "unparsed", text
    for text, expected in (("March 1, 2024 10:00", "2024-03-01T10:00"),
                           ("Sept. 3, 2024 10:00", "2024-09-03T10:00"),
                           ("3 Mar 2024 10:00", "2024-03-03T10:00"),
                           ("Tuesday, 5 March 2024 10:00", "2024-03-05T10:00"),
                           ("Thurs 7 March 2024 10:00", "2024-03-07T10:00")):
        assert parse_timestamp(text, UNKNOWN).utc.startswith(expected), text


def test_precision_and_inferred_epoch_units_are_labelled() -> None:
    assert parse_timestamp("2024-01-15T10:30", UNKNOWN).precision == "minute"
    assert parse_timestamp("2024-01-15T10:30:00", UNKNOWN).precision == "second"
    assert parse_timestamp("2024-01-15", UNKNOWN).precision == "date"
    assert "unit inferred" in parse_timestamp("1700000000", UNKNOWN).tz
    assert parse_timestamp("1700000000", TimestampOptions(epoch="seconds")).tz == "UTC (epoch seconds)"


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
