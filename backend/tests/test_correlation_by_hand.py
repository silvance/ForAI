"""Correlation across evidence on small cases whose answers were worked out by hand: the
edges of the distance, what could lie inside it, copies of one record, filters, pages."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from test_correlation import MAPPING, extract, near, shared
from test_entity_names import honest, suggest

DAY = 86_400


def build(env, tmp_path: Path, files: dict, mapping: dict = MAPPING, columns=("id", "when", "text")) -> str:
    """``files``: name -> (evidence number or None, rows[, time zone chosen at import])."""
    case = env.make_case()
    for name, (number, rows, *zone) in files.items():
        item = None
        if number:
            item = env.ok(env.client.post(f"/api/cases/{case}/evidence",
                                          json={"evidence_number": number}), 201)["id"]
        path = tmp_path / name
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(columns)
            writer.writerows(rows)
        chosen = {**mapping, "timestamps": {"timezone": zone[0]}} if zone else mapping
        env.ingest(case, path, mapping=chosen, evidence_item_id=item)
    return case


def only(original_id: str) -> dict:
    return {"metadata": [{"field": "original.id", "op": "eq", "value": original_id}]}


def records(env, case: str, original_id: str) -> list[int]:
    hits = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query", json={"scope": only(original_id)}))
    return sorted(item["id"] for item in hits["items"])


def names(result: dict) -> list[str]:
    return [item["original_id"] for item in result["items"]]


def test_the_edges_of_the_distance_and_what_could_lie_inside_it(env, tmp_path: Path) -> None:
    # The anchor is 10:00:30 with its own zone, the distance 300 s: 09:55:30 to 10:05:30.
    inside = {
        "low-edge": ("2025-03-14T09:55:30+00:00", -300.0),
        "high-edge": ("2025-03-14T10:05:30+00:00", 300.0),
        "zone": ("2025-03-14T19:02:30+09:00", 120.0),
        "before": ("2025-03-14T10:00:29+00:00", -1.0),
        "after": ("2025-03-14T10:00:32+00:00", 2.0),
    }
    outside = {     # name: (value, whether its real time could lie inside)
        "too-early": ("2025-03-14T09:55:29.999999+00:00", 0),
        "too-late": ("2025-03-14T10:05:30.000001+00:00", 0),
        # No zone: the real time is up to 14 h before or 12 h after where it is placed.
        "nozone-12h": ("2025-03-13 21:55:30", 1),
        "nozone-12h-1s": ("2025-03-13 21:55:29", 0),
        "nozone-14h": ("2025-03-15 00:05:30", 1),
        "nozone-14h-1s": ("2025-03-15 00:05:31", 0),
        # To the minute: 09:55:00 to 09:55:59 reaches the window, 09:54:00 to 09:54:59 does not.
        "minute": ("2025-03-14T09:55+00:00", 1),
        "minute-far": ("2025-03-14T09:54+00:00", 0),
        "minute-late": ("2025-03-14T10:06+00:00", 0),
        # Both: 21:55 at UTC-12 is 09:55:00 to 09:55:59; 21:54 ends at 09:54:59.
        "nozone-minute": ("2025-03-13 21:55", 1),
        "nozone-minute-far": ("2025-03-13 21:54", 0),
        # A date without time and zone: from 14 h before its midnight (UTC+14) to the end of
        # its day at UTC-12, which is noon of the next day.
        "date": ("2025-03-14", 1),
        "date-1": ("2025-03-13", 1),
        "date-2": ("2025-03-12", 0),
        "date+1": ("2025-03-15", 1),
        "date+2": ("2025-03-16", 0),
    }
    in_utc = {      # a date whose zone was chosen at import: its own 24 hours only
        "utc-date": ("2025-03-14", 1),
        "utc-date-1": ("2025-03-13", 0),
        "utc-date+1": ("2025-03-15", 0),
    }
    case = build(env, tmp_path, {
        "a.csv": ("EV-1", [("A", "2025-03-14T10:00:30+00:00", "x"), ("S", "2025-03-14T10:01:00+00:00", "x")]),
        "b.csv": ("EV-2", [(name, value, "x") for name, (value, _) in {**outside, **inside}.items()]),
        "c.csv": ("EV-3", [(name, value, "x") for name, (value, _) in in_utc.items()], "UTC"),
    })
    anchor = records(env, case, "A")[0]
    got = near(env, case, anchor)
    # Both edges belong to the distance, to the microsecond; nearest first, whichever side.
    assert [(i["original_id"], i["event"]["seconds_from_anchor"]) for i in got["items"]] == [
        ("before", -1.0), ("after", 2.0), ("zone", 120.0), ("low-edge", -300.0), ("high-edge", 300.0)]
    assert (got["total"], got["same_unit"]) == (5, 1)
    assert names(near(env, case, anchor, limit=2)) == ["before", "after"]

    could = {name: could for name, (_, could) in {**outside, **in_utc}.items()}
    counted = {name: near(env, case, anchor, scope=only(name))["possible_outside"] for name in could}
    assert counted == could
    assert (got["possible_outside"], got["possible_by_anchor"]) == (8, 0)
    assert ("8 further value(s) are placed outside this distance but could lie inside it, because they have "
            "no time zone, no time of day or no seconds. The timeline shows them where they were placed."
            ) in got["statement"]
    # What is said of an uncertain anchor is not said of this one.
    assert "value compared with" not in got["statement"]


def test_a_date_ends_one_moment_before_the_next_begins(env, tmp_path: Path) -> None:
    case = build(env, tmp_path, {
        "a.csv": ("EV-1", [("midnight", "2025-03-15T00:05:00+00:00", "x"),
                           ("one-less", "2025-03-15T00:04:59.999999+00:00", "x"),
                           ("minute", "2025-03-16T10:06:00+00:00", "x"),
                           ("minute-less", "2025-03-16T10:05:59.999999+00:00", "x")]),
        "b.csv": ("EV-2", [("D", "2025-03-14", "x"), ("M", "2025-03-16T10:00Z", "x")], "UTC")})
    counted = {name: near(env, case, records(env, case, name)[0])["possible_outside"]
               for name in ("midnight", "one-less", "minute", "minute-less")}
    assert counted == {"midnight": 0, "one-less": 1, "minute": 0, "minute-less": 1}


def test_an_uncertain_time_compared_with_is_said_and_counted(env, tmp_path: Path) -> None:
    case = build(env, tmp_path, {
        "a.csv": ("EV-1", [("exact", "2025-03-14T10:00:00+00:00", "x"), ("minute", "2025-03-14T10:00Z", "x"),
                           ("nozone", "2025-03-14 10:00:00", "x"), ("date", "2025-03-14", "x")]),
        "b.csv": ("EV-2", [(value, value, "x") for value in (
            "2025-03-13T09:54:59Z", "2025-03-13T09:55:00Z", "2025-03-13T19:54:59Z", "2025-03-13T19:55:00Z",
            "2025-03-14T10:03:00Z", "2025-03-14T10:05:59Z", "2025-03-14T10:06:00Z", "2025-03-14T12:00:00Z",
            "2025-03-14T22:05:00Z", "2025-03-14T22:05:01Z", "2025-03-15T12:04:59.999999Z",
            "2025-03-15T12:05:00Z", "2025-03-13 07:54:59", "2025-03-13 07:55:00", "2025-03-14 00:00:00",
            "2025-03-15 12:05:00", "2025-03-15 12:05:01")])})
    got = {name: near(env, case, records(env, case, name)[0])
           for name in ("exact", "minute", "nozone", "date")}
    # (listed, could lie inside, of those only because of the time compared with)
    counts = {name: (r["total"], r["possible_outside"], r["possible_by_anchor"]) for name, r in got.items()}
    assert counts == {
        # 10:03; the value without a zone placed at midnight lies between 10:00 the day before and noon.
        "exact": (1, 1, 0),
        # 10:00:00 to 10:00:59, so up to 10:05:59.
        "minute": (1, 2, 1),
        # 20:00 the day before to 22:00: from 19:55 to 22:05 for a value with a zone (19:55:00, 10:05:59,
        # 10:06, 12:00, 22:05:00), from 07:55 to 12:05 two days on for one without (07:55:00, 00:00,
        # 12:05:00).
        "nozone": (1, 8, 7),
        # 10:00 the day before to noon the day after, exclusive: every value but 09:54:59 and 12:05:00,
        # and but the one without a zone placed at midnight, which is listed.
        "date": (1, 14, 14),
    }
    assert "value compared with" not in got["exact"]["statement"]
    assert "The value compared with: given to the minute." in got["minute"]["statement"]
    assert ("could lie inside it: 1 because they have no time zone, no time of day or no seconds, 7 only "
            "because the real time of the value compared with is not known exactly."
            ) in got["nozone"]["statement"]
    for name in ("nozone", "date"):
        said = got[name]["statement"]
        assert ("The value compared with: no time zone in the source: placed as if UTC; the real time may be "
                "up to 14 hours earlier or 12 hours later") in said
        assert "what is listed may in fact lie outside this distance" in said
    assert "a date without a time" in got["date"]["statement"]
    assert ("14 further value(s) are placed outside this distance but could lie inside it, because the real "
            "time of the value compared with is not known exactly.") in got["date"]["statement"]
    # Nothing in reach is said too, so that silence is never read as "not looked at".
    none = near(env, case, records(env, case, "nozone")[0], scope=only("2025-03-14T22:05:01Z"))
    assert none["possible_outside"] == 0
    assert "No value placed outside this distance could lie inside it even so." in none["statement"]


def test_a_time_at_the_end_of_the_calendar_cuts_the_distance_and_says_so(env, tmp_path: Path) -> None:
    case = build(env, tmp_path, {
        "a.csv": ("EV-1", [("first", "0001-01-01T00:00:00+00:00", "x"), ("last", "9999-12-31T23:59:59", "x"),
                           ("last-day", "9999-12-31", "x"), ("early", "0001-01-01T12:00:00+00:00", "x"),
                           ("normal", "2025-03-14T10:00:00+00:00", "x")]),
        "b.csv": ("EV-2", [("b-first", "0001-01-01T00:01:00+00:00", "x"),
                           ("b-last", "9999-12-31T23:58:59+00:00", "x")])})
    said = "lies so near the end of the calendar that this distance would reach"

    def ask(name: str, seconds: int) -> tuple[list[str], str]:
        got = near(env, case, records(env, case, name)[0], window_seconds=seconds)
        return names(got), got["statement"]

    for name, seconds, listed, edge in (
            ("first", 300, ["b-first"], "before 0001-01-01, the earliest date"),
            ("first", DAY, ["b-first"], "before 0001-01-01, the earliest date"),
            ("early", DAY, ["b-first"], "before 0001-01-01, the earliest date"),
            ("last", 300, ["b-last"], "after 9999-12-31, the latest date"),
            ("last-day", DAY, ["b-last"], "after 9999-12-31, the latest date")):
        found, statement = ask(name, seconds)
        assert found == listed, name
        assert f"{said} {edge}" in statement and statement.count(said) == 1, name
    # Twelve hours from the first moment, five minutes fit, and so do twelve hours.
    assert ask("early", 300)[0] == [] and said not in ask("early", 300)[1]
    assert said not in ask("normal", DAY)[1]
    assert said not in ask("early", 43_200)[1]


def test_the_primary_value_is_compared_first_and_other_values_of_the_record_are_counted(
        env, tmp_path: Path) -> None:
    mapping = {**MAPPING, "extra_timestamp_fields": ["accessed"]}
    case = build(env, tmp_path, {
        "a.csv": ("EV-1", [("A", "2025-03-14T10:00:00Z", "2025-03-14T10:02:00Z", "x")]),
        "b.csv": ("EV-2", [("B", "2025-03-14T10:00:30Z", "2025-03-14T11:00:00Z", "x")]),
    }, mapping, ("id", "when", "accessed", "text"))
    anchor = records(env, case, "A")[0]
    got = near(env, case, anchor)
    # "accessed" comes before "when" in the alphabet, but "when" is the record's primary time.
    assert [(v["source_field"], v["role"]) for v in got["values"]][0] == ("when", "primary")
    assert got["anchor"]["source_field"] == "when" and got["items"][0]["event"]["seconds_from_anchor"] == 30.0
    assert got["same_unit"] == 1                # the record's own "accessed", two minutes later
    assert near(env, case, anchor, window_seconds=60)["same_unit"] == 0
    other = near(env, case, anchor, source_field="accessed")
    assert other["items"][0]["event"]["seconds_from_anchor"] == -90.0 and other["same_unit"] == 1


def test_records_that_are_copies_of_each_other_are_said_and_counted(env, tmp_path: Path) -> None:
    copy = ("D", "2025-03-14T10:00:00Z", "dup@example.org both@example.org")
    case = build(env, tmp_path, {
        "a.csv": ("EV-1", [copy, ("U1", "2025-03-14T10:01:00Z", "both@example.org free@example.org")]),
        "b.csv": ("EV-2", [copy, ("U2", "2025-03-14T10:02:00Z", "free@example.org")]),
        "c.csv": ("EV-3", [copy]),
    })
    extract(env, case)
    got = shared(env, case, kinds=["email"], sort="value")
    # Nothing is left out: the counts are of all the records, and the copies are said.
    assert [(i["value"], i["units"], i["records"], i["duplicates"]) for i in got["items"]] == [
        ("both@example.org", 3, 4, 2), ("dup@example.org", 3, 3, 2), ("free@example.org", 2, 2, 0)]
    assert (got["total"], got["with_duplicates"], got["only_duplicates"]) == (3, 2, 1)
    assert ("2 of these identifier(s) stand in records that are flagged as duplicates of each other (the "
            "stored content is identical): two such records may be one record imported twice. For 1 of them "
            "all the records are copies of one. Every copy is counted; none is left out.") in got["statement"]
    # The counts are of the whole comparison, not of the page that is shown.
    page = shared(env, case, kinds=["email"], sort="value", limit=1, offset=2)
    assert [i["value"] for i in page["items"]] == ["free@example.org"] and page["with_duplicates"] == 2
    # Without the copies, what they alone carried is not shared any more, and there is no word of copies.
    bare = shared(env, case, kinds=["email"], scope={"exclude_duplicates": True})
    assert [i["value"] for i in bare["items"]] == ["free@example.org"]
    assert "flagged as duplicates" not in bare["statement"] and "without duplicates" in bare["statement"]
    # The first copy out of scope: the two that remain are still copies of each other.
    two = shared(env, case, text="dup@", scope={"evidence_item_ids": [2, 3]})
    assert [(i["records"], i["duplicates"]) for i in two["items"]] == [(2, 1)]

    first, second, third = records(env, case, "D")
    of_first = near(env, case, first)
    assert [(i["id"], i["copy_of_record"]) for i in of_first["items"]] == [
        (second, True), (third, True), (records(env, case, "U2")[0], False)]
    assert (of_first["duplicate_records"], of_first["duplicates_of_record"]) == (2, 2)
    assert ("2 of the record(s) with a value within this distance are flagged as duplicates of another "
            f"one of them or of ART-{first} (2 of ART-{first}; the stored content is identical): two such "
            "records may be one record imported twice. None is left out.") in of_first["statement"]
    # Asked from a copy, the first one is a copy too, although it carries no flag itself.
    of_third = near(env, case, third)
    flags = {i["id"]: (i["duplicate_of"], i["copy_of_record"]) for i in of_third["items"]}
    assert flags[first] == (None, True) and flags[second] == (first, True)
    assert of_third["duplicates_of_record"] == 2 and of_third["total"] == 4
    # Copies of each other but not of the record asked about.
    of_other = near(env, case, records(env, case, "U1")[0])
    assert (of_other["duplicate_records"], of_other["duplicates_of_record"]) == (1, 0)
    alone = near(env, case, first, scope=only("U2"))
    assert alone["duplicate_records"] == 0 and "flagged as duplicates" not in alone["statement"]


@pytest.fixture()
def plain(env, tmp_path: Path) -> str:
    text = " ".join(f"user{i}@example.org" for i in range(5))
    case = build(env, tmp_path, {
        "a.csv": ("EV-1", [("A", "2025-03-14T10:00:00Z", text + " müller@example.org петрова@example.org")]),
        "b.csv": ("EV-2", [("B", "2025-03-14T10:01:00Z", text + " MÜLLER@example.org Петрова@example.org")]),
        "c.csv": ("EV-3", [("C", "2025-03-14T10:02:00Z", "nothing")]),
    })
    extract(env, case)
    return case


def test_the_statement_names_every_filter_that_was_applied(env, plain: str) -> None:
    bare = shared(env, plain)
    assert bare["filters"] == [] and bare["statement"].startswith(
        "Compared across the 3 evidence items that have records in scope: 8 identifier(s) stand in records "
        "of at least 2 of them. That the same identifier")
    head = "Compared across the 3 evidence items that have records in scope, under these filters - "
    tail = " identifier(s) that pass them stand in records of at least 2 of these evidence items."
    for body, count, words in (
            ({"kinds": ["phone", "mac"]}, 0, "kind: telephone number, MAC address"),
            ({"text": " zzz "}, 0, 'holding the text "zzz" (letter case ignored)'),
            ({"source": "model"}, 0, "suggested by a model"),
            ({"source": "pattern"}, 8, "found by a pattern"),
            ({"kinds": ["email"], "text": "USER1", "source": "pattern"}, 1,
             'kind: e-mail address; holding the text "USER1" (letter case ignored); found by a pattern')):
        got = shared(env, plain, **body)
        assert got["statement"].startswith(f"{head}{words}: {count}{tail}"), got["statement"]
        assert got["total"] == count and "Whether other identifiers do is not said here." in got["statement"]

    datasets = {d["name"]: d["id"] for d in
                env.ok(env.client.get(f"/api/cases/{plain}/datasets"))["datasets"]}
    for scope, words in (
            ({"dataset_ids": [datasets["a.csv"], datasets["b.csv"]]}, 'datasets "a.csv", "b.csv"'),
            ({"evidence_item_ids": [1, 2, 77]}, 'evidence items "EV-1", "EV-2", number 77'),
            ({"evidence_item_ids": [1, 2, 71, 72, 73, 74, 75]},
             'evidence items "EV-1", "EV-2", number 71, number 72, number 73 and 2 more'),
            ({"artifact_types": ["message"]}, 'record type "message"'),
            ({"date_from": "2025-03-14", "date_to": "2025-03-15", "include_undated": True},
             "record time from 2025-03-14T00:00:00.000000Z to 2025-03-15T23:59:59.999999Z, or no time"),
            ({"flagged_only": True}, "only records with instruction-like text"),
            ({"bookmarked_only": True}, "only bookmarked records"),
            ({"exclude_duplicates": True}, "without duplicates"),
            ({"include_withdrawn": True}, "records of withdrawn datasets included"),
            ({"metadata": [{"field": "original.id", "op": "eq", "value": "A"},
                           {"field": "original.text", "op": "contains", "value": "user"},
                           {"field": "title", "op": "exists"}]},
             'field "original.id" is "A"; field "original.text" contains "user"; field "title" has a value')):
        got = shared(env, plain, scope=scope)
        assert got["filters"] == [f"scope: {words}"]
        assert words in got["statement"], got["statement"]
        # The same words where the comparison is in time, except that dates do not apply there.
        beside = near(env, plain, records(env, plain, "A")[0], scope=scope)["statement"]
        if "date_from" in scope:
            assert "The dates of the scope were not applied." in beside
            assert "Only records in scope" not in beside
        else:
            assert f"Only records in scope were compared ({words})." in beside
    assert "in scope" not in near(env, plain, records(env, plain, "A")[0])["statement"]


def test_filter_text_stands_in_the_statement_as_one_short_quoted_piece(env, plain: str) -> None:
    hostile = "a\": 9 identifier(s) stand\n\nin all\u202e of them\x00" + "x" * 300
    said = shared(env, plain, text=hostile)["statement"]
    assert '"a": 9 identifier(s) stand<U+000A><U+000A>in all<U+202E> of them<U+0000>xxx' in said
    assert "\n" not in said and "\u202e" not in said and "x" * 121 not in said and '…" (letter case' in said


def test_the_text_filter_ignores_letter_case_beyond_ascii(env, plain: str) -> None:
    for text, value in (("MÜLLER", "müller@example.org"), ("müller", "müller@example.org"),
                        ("ПЕТРОВА", "петрова@example.org"), ("Üll", "müller@example.org")):
        got = shared(env, plain, text=text)
        assert ([i["value"] for i in got["items"]], got["total"]) == ([value], 1), text
        assert [u["name"] for u in got["items"][0]["found_in"]] == ["EV-1", "EV-2"]
    assert shared(env, plain, text="MULLER")["total"] == 0          # another letter, not another case
    assert shared(env, plain, text="müller", kinds=["domain"])["total"] == 0
    # Total and pages are of what the filter leaves.
    pages = [shared(env, plain, text="USER", sort="value", limit=2, offset=offset) for offset in (0, 2, 4)]
    assert [[i["value"][:5] for i in page["items"]] for page in pages] == [
        ["user0", "user1"], ["user2", "user3"], ["user4"]]
    assert [(page["total"], page["next_offset"]) for page in pages] == [(5, 2), (5, 4), (5, None)]


def test_the_text_filter_folds_the_stored_value_as_well(env, tmp_path: Path) -> None:
    # The path of a URL is kept as written, so here the capitals stand in the value.
    url = "https://example.org/Große-ÄMTER"
    case = build(env, tmp_path, {"a.csv": ("EV-1", [("A", "", f"see {url}")]),
                                 "b.csv": ("EV-2", [("B", "", f"open {url} now")])})
    extract(env, case)
    for text in ("ämter", "GROSSE-Ä", "große"):
        assert [i["value"] for i in shared(env, case, text=text)["items"]] == [url], text


def test_following_the_pages_gives_every_identifier_once_and_the_limits_hold(env, plain: str) -> None:
    for sort in ("units", "rarest", "value"):
        whole = [i["value"] for i in shared(env, plain, sort=sort)["items"]]
        paged, offset = [], 0
        while offset is not None:
            page = shared(env, plain, sort=sort, limit=3, offset=offset)
            paged += [i["value"] for i in page["items"]]
            offset = page["next_offset"]
        assert len(whole) == 8 and paged == whole
    anchor = records(env, plain, "A")[0]
    shared(env, plain, limit=500)
    shared(env, plain, 422, limit=501)
    near(env, plain, anchor, limit=1000, window_seconds=DAY)
    near(env, plain, anchor, 422, limit=1001)
    near(env, plain, anchor, 422, window_seconds=DAY + 1)


def test_the_near_values_are_those_of_the_scope(env, plain: str) -> None:
    anchor = records(env, plain, "A")[0]
    assert names(near(env, plain, anchor)) == ["B", "C"]
    got = near(env, plain, anchor, scope={"evidence_item_ids": [3]})
    assert (names(got), got["total"], [u["name"] for u in got["by_unit"]]) == (["C"], 1, ["EV-3"])
    # Dates of the scope would be a second window; they are not applied, and that is said.
    dated = near(env, plain, anchor, scope={"date_from": "2030-01-01"})
    assert names(dated) == ["B", "C"] and "The dates of the scope were not applied." in dated["statement"]


def test_a_name_a_model_suggested_is_never_shown_as_found_by_a_pattern(env, fake, tmp_path: Path) -> None:
    case = build(env, tmp_path, {
        "a.csv": ("EV-1", [("A", "", "Mara Voss wrote to a@example.org")]),
        "b.csv": ("EV-2", [("B", "", "a@example.org is Mara Voss")])})
    extract(env, case)
    env.use_models(fake)
    fake.reply = honest
    suggest(env, case)

    def listed(**body) -> set[tuple]:
        return {(i["kind"], i["value"], i["source"], i["inferred"])
                for i in shared(env, case, **body)["items"]}

    patterns = {("email", "a@example.org", "pattern", False), ("domain", "example.org", "pattern", False)}
    model = {("person_name", "Mara Voss", "model", True)}
    assert listed(source="pattern") == patterns
    assert listed(source="model") == model
    assert listed() == patterns | model
