"""Correlation across evidence items: which identifiers stand in more than one, which
values of other items lie near one record's in time - and what each list had to leave out."""

from __future__ import annotations

from pathlib import Path

import pytest

MAPPING = {"artifact_type": "message", "timestamp_field": "when", "original_id_field": "id",
           "timestamps": {"timezone": "unknown"}}
HOSTILE = "x'); DROP TABLE entities; --"

FILES = {
    # name: (evidence number or None, rows of id, when, text)
    "phone_a.csv": ("EV-1", [
        ("A1", "2025-03-14T10:00:00+00:00", "write to shared@example.org or only-a@example.org"),
        ("A2", "2025-03-14T10:04:00+00:00", "common@example.org called"),
        ("A3", "", "shared@example.org again, no time on this one"),
    ]),
    "phone_b.csv": ("EV-2", [
        ("B1", "2025-03-14T12:03:00+02:00", "from shared@example.org"),
        ("B2", "2025-03-14T10:30:00+00:00", "common@example.org <script>alert(1)</script>"),
        ("B3", "2025-03-14 03:00:00", "no zone in the source"),
        ("B4", "2025-03-14", "a date without a time"),
    ]),
    "laptop.csv": ("EV-3", [
        ("C1", "2025-03-14T10:02:00+00:00", "shared@example.org and common@example.org"),
    ]),
    "loose.csv": (None, [
        ("L1", "2025-03-14T10:01:00+00:00", "shared@example.org and only-loose@example.org"),
        ("L2", "2025-03-14T10:01:30+00:00", "nothing to find here"),
    ]),
}


@pytest.fixture()
def case(env, tmp_path: Path) -> str:
    case = env.make_case()
    for name, (number, rows) in FILES.items():
        item = None
        if number:
            item = env.ok(env.client.post(f"/api/cases/{case}/evidence",
                                          json={"evidence_number": number}), 201)["id"]
        path = tmp_path / name
        path.write_text("id,when,text\n" + "".join(f'{i},{when},"{text}"\n' for i, when, text in rows),
                        encoding="utf-8", newline="\n")
        env.ingest(case, path, mapping=MAPPING, evidence_item_id=item)
    return case


def extract(env, case: str) -> None:
    env.ok(env.client.post(f"/api/cases/{case}/entities/extract"), 202)
    env.wait_jobs(case)


def shared(env, case: str, expect: int = 200, **body) -> dict:
    return env.ok(env.client.post(f"/api/cases/{case}/correlation/identifiers", json=body), expect)


def near(env, case: str, artifact: int, expect: int = 200, **body) -> dict:
    return env.ok(env.client.post(f"/api/cases/{case}/correlation/near",
                                  json={"artifact_id": artifact, **body}), expect)


def record(env, case: str, original_id: str) -> int:
    hits = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query",
                                  json={"scope": {"metadata": [{"field": "original.id", "op": "eq",
                                                                "value": original_id}]}}))["items"]
    assert len(hits) == 1, (original_id, hits)
    return hits[0]["id"]


def test_identifiers_in_more_than_one_item_and_what_the_comparison_leaves_out(env, case: str) -> None:
    before = shared(env, case)
    assert before["items"] == [] and before["coverage"]["records_not_examined"] == 10
    assert "have NOT been examined" in before["coverage"]["statement"]

    extract(env, case)
    # The domain of the addresses is an identifier too: in every item and in most records,
    # it says least, and with "rarest" it comes last.
    everything = shared(env, case, sort="rarest")
    assert [(i["kind"], i["value"], i["units"], i["records"]) for i in everything["items"]] == [
        ("email", "common@example.org", 3, 3), ("email", "shared@example.org", 3, 4),
        ("domain", "example.org", 3, 6)]
    found = shared(env, case, kinds=["email"])
    assert [(i["value"], i["units"], i["records"], i["in_every_unit"]) for i in found["items"]] == [
        ("common@example.org", 3, 3, True), ("shared@example.org", 3, 4, True)]
    assert found["total"] == 2 and found["next_offset"] is None
    assert [u["name"] for u in found["units"]] == ["EV-1", "EV-2", "EV-3"]
    assert [(u["name"], u["records"]) for u in found["items"][1]["found_in"]] == [
        ("EV-1", 2), ("EV-2", 1), ("EV-3", 1)]
    # The times are of the records, as placed; the record without a time adds none.
    first = found["items"][1]["found_in"][0]
    assert (first["first_utc"], first["last_utc"]) == ("2025-03-14T10:00:00.000000Z",) * 2
    # What the comparison could not use is counted and said, not dropped silently.
    assert found["records_left_out"] == 2
    assert "2 record(s) in scope belong to no evidence item and are left out" in found["statement"]
    assert "It does not show that they belong to the same person" in found["statement"]
    assert found["coverage"]["records_not_examined"] == 0

    # By dataset nothing is left out, and the fourth file counts.
    by_dataset = shared(env, case, across="dataset", sort="rarest", kinds=["email"])
    assert [(i["value"], i["units"], i["records"]) for i in by_dataset["items"]] == [
        ("common@example.org", 3, 3), ("shared@example.org", 4, 5)]
    assert by_dataset["records_left_out"] == 0 and "left out" not in by_dataset["statement"]
    assert not by_dataset["items"][0]["in_every_unit"] and by_dataset["items"][1]["in_every_unit"]
    assert [i["value"] for i in shared(env, case, across="dataset", min_units=4)["items"]] == [
        "shared@example.org", "example.org"]
    assert shared(env, case, text="COMMON")["total"] == 1
    assert shared(env, case, kinds=["phone"])["items"] == []

    # A scope of one item leaves nothing to compare, and the result says that.
    one = shared(env, case, scope={"evidence_item_ids": [1]})
    assert one["items"] == [] and "there is nothing to compare across evidence items" in one["statement"]
    # A withdrawn dataset is out of the comparison like out of everything else.
    datasets = {d["name"]: d["id"] for d in env.ok(env.client.get(f"/api/cases/{case}/datasets"))["datasets"]}
    in_laptop = record(env, case, "C1")
    env.ok(env.client.post(f"/api/cases/{case}/datasets/{datasets['laptop.csv']}/withdraw",
                           json={"withdrawn": True, "reason": "wrong device"}))
    after = shared(env, case, kinds=["email"])
    assert [(i["value"], i["units"], i["in_every_unit"]) for i in after["items"]] == [
        ("common@example.org", 2, False), ("shared@example.org", 2, False)]
    assert shared(env, case, kinds=["email"], scope={"include_withdrawn": True})["items"][0]["units"] == 3
    # A comparison started from a record of the withdrawn dataset says that it is one.
    said = "itself belongs to a withdrawn dataset"
    assert said in near(env, case, in_laptop)["statement"]
    assert said in near(env, case, in_laptop, across="dataset")["statement"]
    assert said not in near(env, case, record(env, case, "A1"))["statement"]


def test_values_of_other_items_near_in_time_nearest_first_with_what_is_uncertain(env, case: str) -> None:
    a1, a3, l1 = (record(env, case, name) for name in ("A1", "A3", "L1"))
    got = near(env, case, a1)
    assert got["anchor"]["utc"] == "2025-03-14T10:00:00.000000Z" and got["anchor"]["source_field"] == "when"
    # C1 two minutes later, B1 three (its own offset applied); the loose records and A2 are not listed.
    assert [(i["unit"]["name"], i["event"]["seconds_from_anchor"]) for i in got["items"]] == [
        ("EV-3", 120.0), ("EV-2", 180.0)]
    assert (got["total"], got["same_unit"], got["possible_outside"]) == (2, 1, 2)
    assert got["by_unit"] == [{"id": 2, "name": "EV-2", "values": 1}, {"id": 3, "name": "EV-3", "values": 1}]
    statement = got["statement"]
    assert statement.startswith('Within 5 minutes of 2025-03-14T10:00:00.000000Z (the value of "when" of '
                                f"ART-{a1}): 2 timestamp value(s) in records of 2 other evidence items.")
    assert "1 more in the same evidence item are not listed here." in statement
    assert "The clocks of different devices are not synchronised" in statement
    assert "2 further value(s) are placed outside this distance but could lie inside it" in statement
    assert "2 record(s) in scope belong to no evidence item and are left out" in statement

    # A narrower distance, and the same question by dataset: the loose file is nearest.
    assert near(env, case, a1, window_seconds=60)["items"] == []
    by_dataset = near(env, case, a1, across="dataset", window_seconds=3600)
    assert [i["event"]["seconds_from_anchor"] for i in by_dataset["items"]] == [
        60.0, 90.0, 120.0, 180.0, 1800.0]
    assert by_dataset["items"][0]["unit"]["name"] == "loose.csv" and by_dataset["same_unit"] == 1
    assert "left out" not in by_dataset["statement"]

    # A value without a zone that falls inside the distance is listed and says what it is.
    wide = near(env, case, a1, window_seconds=86_400)
    no_zone = [i for i in wide["items"] if i["event"]["status"] == "unknown_tz"]
    assert len(no_zone) == 2 and all("no time zone in the source" in i["event"]["uncertainty"]
                                     for i in no_zone)
    assert wide["uncertain_listed"] == 2 and wide["possible_outside"] == 0
    assert "2 of the listed value(s) carry no time zone of their own or no time of day" in wide["statement"]
    assert "the nearest 1 are listed" in near(env, case, a1, window_seconds=86_400, limit=1)["statement"]

    # No time: nothing is near, and no time is made up. No item: nothing to compare with.
    untimed = near(env, case, a3)
    assert untimed["items"] == [] and untimed["anchor"] is None
    assert "no timestamp value that could be placed in time" in untimed["statement"]
    loose = near(env, case, l1)
    assert loose["items"] == [] and "belongs to no evidence item" in loose["statement"]
    assert near(env, case, l1, across="dataset")["total"] == 4      # A1, C1, B1, A2

    assert near(env, case, a1, 404, source_field="modified")["error"]["code"] == "not_found"
    assert near(env, case, 99999, 404)["error"]["code"] == "not_found"


def test_text_from_requests_and_records_is_only_ever_data(env, case: str) -> None:
    extract(env, case)
    assert shared(env, case, text=HOSTILE)["items"] == []
    assert shared(env, case, text="%")["items"] == []           # not a pattern: no value holds a percent sign
    assert shared(env, case, 422, across="a.id; DROP TABLE artifacts")["error"]["code"] == "invalid"
    assert shared(env, case, 422, sort="e.value; --")["error"]["code"] == "invalid"
    assert near(env, case, 1, 422, across="source_file_id")["error"]["code"] == "invalid"
    assert near(env, case, 1, 404, source_field=HOSTILE)["error"]["code"] == "not_found"
    # Everything is still there, and markup in a record comes back as the text it is.
    assert shared(env, case)["total"] == 3
    b2 = record(env, case, "B2")
    listed = near(env, case, record(env, case, "A2"), window_seconds=3600)["items"]
    assert any(i["id"] == b2 and "<script>alert(1)</script>" in i["preview"] for i in listed)
