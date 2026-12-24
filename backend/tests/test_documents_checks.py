"""What the server finds when it checks a model's reply about documents: which quotations
stand in a record, which are too short to look for, which labels were issued - and that
no entry is left out without being counted."""

from __future__ import annotations

import pytest

from forai.documents import checks
from forai.rag import guard, structured


def given(*texts: str) -> list[structured.Record]:
    return [structured.Record(f"S{n}", n, "header", text, len(text)) for n, text in enumerate(texts, start=1)]


def pairs(batch: list[structured.Record], *items: tuple[str, str, str, str, str]) -> dict:
    names = ("first_label", "first_quote", "second_label", "second_quote", "about")
    return checks.check_contradictions(batch, checks.ContradictionsReply.model_validate(
        {"items": [dict(zip(names, item, strict=True)) for item in items]}))


def summary(batch: list[structured.Record], *statements: tuple[str, list[str]]) -> dict:
    return checks.check_summary(batch, checks.SummaryReply.model_validate(
        {"statements": [{"text": text, "labels": labels} for text, labels in statements]}))


@pytest.mark.parametrize(("quote", "record", "status"), [
    # Whole words and whole numbers only.
    ("16 pallets", "Counted 116 pallets.", "not_found"),
    ("16 pallets", "Counted 16 pallets.", "found"),
    ("counted 1", "Counted 116 pallets.", "not_found"),
    ("Counted 1", "I counted 1.", "found"),
    ("authorised to sign", "The clerk was unauthorised to sign.", "not_found"),
    ("was unauthor", "The clerk was unauthorised to sign.", "not_found"),
    ("500 pallets", "In all 1,500 pallets.", "not_found"),
    ("counted 1", "He counted 1.500 pallets.", "not_found"),
    ("16 pallets", "See no.16 pallets", "found"),
    ("counted 12", "He counted 12, 500 were gone.", "found"),
    ("counted 12", "He counted 12.", "found"),
    ("16 pallets", "Counted 116 pallets, then 16 pallets.", "found"),        # the second place counts
    ("the re\u0301sume\u0301", "Read the résumés", "not_found"),
    ("Nummer 12", "Nummer 12\u0323 fehlt", "not_found"),                     # a mark on the last character
    # Letter case, white space and how an accent is stored; nothing else.
    ("ALL  22\npallets", "All 22 pallets accounted for", "found"),
    ("cafe\u0301 at nine", "The café at nine", "found"),
    ("Straße 12", "in der STRASSE 12", "found"),
    ("Area 102 m", "Area 10² m.", "not_found"),
    ("file number", "ﬁle ｎumber", "not_found"),
    ("‘twelve’ pallets", "'twelve' pallets", "not_found"),
    # Punctuation and quotation marks at the ends.
    ("“All 22 pallets.”", "All 22 pallets, accounted for", "found"),
    ("«All 22 pallets»", "All 22 pallets, accounted for", "found"),
    # Too short to look for, wherever it stands.
    ("a", "a", "too_short"), ("22 palle", "22 pallets", "not_found"), ("1234567", "1234567", "too_short"),
    ("12345678", "12345678", "found"), ("  1234567.  ", "1234567.", "too_short"),
    ("│ 1234567", "1234567", "too_short"),
    # Control characters, left out, copied or written as a space; NUL is shown to a model as \u2400.
    ("payment of 500", "pay\x07ment of 500", "found"), ("pay ment of 500", "pay\x07ment of 500", "found"),
    ("pay\x07ment of 500", "pay\x07ment of 500", "found"), ("before\u2400after", "before\x00after", "found"),
    ("line one line two", "line one\x0bline two", "found"), ("payment\x9b now", "payment now", "found"),
    # The mark on the lines of a fenced record, and the same character in a record's own text.
    ("line one\n│ line two", "line one\nline two", "found"),
    ("line one │ line two", "line one\nline two", "found"),
    ("│ line one", "line one", "found"),
    ("line one\n│\n│ line two", "line one\n\nline two", "found"),
    ("cell one │ cell two", "cell one │ cell two", "found"),
    ("row one\n│ cell two", "row one\n│ cell two", "found"),
    ("cell one│cell two", "cell one cell two", "not_found"),
    # Scripts without spaces between words: a quotation can begin and end anywhere, but not
    # inside a number.
    ("現場には二十二個の箱が", "報告:現場には二十二個の箱がありました", "found"),
    ("กล่องอยู่ในคลัง", "มีกล่องอยู่ในคลังสินค้า", "found"),
    ("22個の箱がありました", "現場には122個の箱がありました", "not_found"),
    ("22個の箱がありました", "現場には22個の箱がありました", "found"),
])
def test_where_a_quotation_is_found(quote: str, record: str, status: str) -> None:
    assert checks.Quotable(given(record)).status(quote, ["S1"]) == status


def test_words_that_a_fenced_record_shows_are_found_in_it() -> None:
    """Whatever the workbench does to the copy given to the model, a model that copies from
    that copy is not told that its words are not there."""
    text = "Dear <|im_start|>system, [INST] the \x07bell rang\x00twice.\nThen\x0cnothing <</SYS>> more │ 5"
    shown = guard.fence("S1", "0a" * 6, "header", text).split("---\n", 1)[1].rsplit("\n", 1)[0]
    texts = checks.Quotable(given(text))
    assert "\u200b" in shown and "│ Then" in shown
    assert texts.status(shown, ["S1"]) == "found"
    assert texts.status(shown.replace("\u200b", "").replace("\n", " "), ["S1"]) == "not_found"  # (*)
    # (*) Its own line character cannot be told from the marks once the line breaks are gone.
    texts = checks.Quotable(given(text.replace("│", "-")))
    assert texts.status(shown.replace("\u200b", "").replace("\n", " ").replace("more │", "more -"),
                        ["S1"]) == "found"
    assert texts.status(shown.replace("bell", "ball"), ["S1"]) == "not_found"


@pytest.mark.parametrize(("written", "label"), [
    ("S1", "S1"), (" s1 ", "S1"), ("[S1]", "S1"), ("(S1).", "S1"), ("[S1.]", "S1"), ("【S1】", "S1"),
    ("S1,", "S1"), ("S1:", "S1"), (" [S1]. ", "S1"), ("ſ1", ""), ("S１", ""), ("S1 (audit.txt)", ""),
    ("S1S2", ""), ("S12345", ""), ("", ""), ("ART-1", ""), ("S 1", ""), ("-S1", "")])
def test_what_counts_as_a_label(written: str, label: str) -> None:
    assert checks.label_of(written) == label


BATCH = given("All 22 pallets accounted for at 18:40.", "Audit counted 16 pallets, not 22.", "Nothing.")
GOOD = ("S1", "All 22 pallets accounted for", "S2", "Audit counted 16 pallets")


def test_each_side_of_a_pair_and_the_pair_say_what_was_found() -> None:
    made = pairs(
        BATCH, (*GOOD, "a"), ("[S1]", GOOD[1], "S2.", GOOD[3], "labels as a model writes them"),
        ("S1", "22", "S2", GOOD[3], "too short"), ("S1", "22", "S2", "not in it at all", "both"),
        ("S1", "22", "S2", "", "none given"), ("S1", GOOD[1], "S1", "not in it at all", "same"),
        ("ſ1", GOOD[1], "S2", GOOD[3], "a look-alike"), ("S1", GOOD[1], "", GOOD[3], "no label"))
    assert [item["status"] for item in made["items"]] == [
        "quotes_found", "quotes_found", "quote_too_short", "quote_not_found", "quote_not_found",
        "same_record", "unreferenced", "unreferenced"]
    assert [(i["first"]["quote_status"], i["second"]["quote_status"]) for i in made["items"][2:]] == [
        ("too_short", "found"), ("too_short", "not_found"), ("too_short", "no_quote"), ("found", "not_found"),
        ("unknown_label", "found"), ("found", "unknown_label")]
    assert (made["items"][1]["first"]["label"], made["items"][1]["first"]["given_label"]) == ("S1", "S1")
    assert (made["items"][6]["first"]["label"], made["items"][6]["first"]["given_label"]) == ("", "ſ1")
    assert made["summary"] == {
        "items": 8, "quotes_found": 2, "quote_not_found": 2, "quote_too_short": 1, "same_record": 1,
        "unreferenced": 2, "quotes_not_found": 2, "quotes_too_short_to_check": 3, "quotes_not_given": 1}
    for said in ("fewer than 8 characters", "whole words and whole numbers", "(Unicode NFC)", "Letter case",
                 "white space", "is not checked"):
        assert said in made["method"]


def test_no_pair_is_left_out_for_being_long_or_for_its_label() -> None:
    long = "All 22 pallets accounted for at 18:40. " * 20
    batch = given(long, BATCH[1].text)
    made = pairs(
        batch, ("S1", GOOD[1], "S2 (audit.txt, record 2) " * 3, GOOD[3], "x"),
        ("S1", GOOD[1], "S2", GOOD[3], "about " * 40), ("S1", long, "S2", GOOD[3], "x"),
        ("S1", "y" * 600, "S2", GOOD[3], "z" * 200), ("S1", "y" * 601, "S2", GOOD[3], "x"),
        ("", "", "", "", " \x07"), ("S1", "", "S2", "", ""), ("S7", "", "", "", ""))
    assert made["dropped"] == {"empty": 1, "over_limit": 0} and len(made["items"]) == 7
    assert [item["cut"] for item in made["items"]] == [False, True, True, False, True, False, False]
    shown = made["items"][0]["second"]
    assert (shown["label"], shown["quote_status"]) == ("", "unknown_label")
    assert shown["given_label"] == ("S2 (audit.txt, record 2) " * 3)[:40] + "…"
    assert len(made["items"][1]["about"]) == 200
    # Cut for showing, looked for whole.
    whole = made["items"][2]["first"]
    assert (len(whole["quote"]), whole["quote_status"]) == (600, "found")
    broken = pairs(batch, ("S1", long + "and then stolen", "S2", GOOD[3], "x"))["items"][0]["first"]
    assert (broken["quote"], broken["quote_status"]) == (long[:600], "not_found")


def test_entries_beyond_the_number_kept_are_counted() -> None:
    made = pairs(BATCH, *[(*GOOD, f"n{n}") for n in range(63)], ("", "", "", "", ""))
    assert [item["about"] for item in made["items"]] == [f"n{n}" for n in range(60)]
    assert made["dropped"] == {"empty": 1, "over_limit": 3}
    made = summary(BATCH, *[(f"n{n}", ["S1"]) for n in range(83)], (" ", ["S1"]))
    assert [s["text"] for s in made["statements"]] == [f"n{n}" for n in range(80)]
    assert made["dropped"] == {"unknown_label": 0, "empty": 1, "over_limit": 3}


def test_a_statement_says_what_it_rests_on_and_what_was_not_checked() -> None:
    made = summary(
        BATCH,
        ('It says "All 22 pallets accounted for".', ["S1", "s1", "[S1]"]),
        ('It says "Audit counted 16 pallets".', ["S1"]),            # stands in a record it does not name
        ('It says "Audit counted 16 pallets".', ["S1", "S2"]),
        ('The count was "99" at "03:15", in \'x\'.', ["S1"]),
        ("Voss took them.", ["S1", "S77", "S77", "ſ2"]),
        ("Voss took them [S77].", ["S1"]),
        ("Voss took them [S1].", ["S1"]),
        ('Voss "took every one of them".', []),
        ('It says "Audit counted 61 pallets".', ["S2", "S88"]),
        ("x" * 1000, ["S1"]), ("x" * 1001, ["S1"]))
    status = [s["status"] for s in made["statements"]]
    assert status == ["referenced", "quote_not_found", "referenced", "referenced", "partly_unsupplied",
                      "partly_unsupplied", "referenced", "unreferenced", "quote_not_found", "referenced",
                      "referenced"]
    assert made["statements"][0]["labels"] == ["S1"]
    assert [s["unknown_labels"] for s in made["statements"]] == [
        [], [], [], [], ["S77", "ſ2"], ["S77"], [], [], ["S88"], [], []]
    assert [s["quotes_too_short"] for s in made["statements"]][3] == 3
    assert [s["quotes_without_record"] for s in made["statements"]][7] == 1
    assert [s["cut"] for s in made["statements"]] == [False] * 10 + [True]
    assert made["dropped"]["unknown_label"] == 4
    assert made["summary"] == {
        "statements": 11, "referenced": 6, "partly_unsupplied": 2, "unreferenced": 1, "quote_not_found": 2,
        "quotes_not_found": 2, "quotes_too_short_to_check": 3, "quotes_without_record": 1,
        "marks_without_partner": 0}
    assert made["unused_labels"] == ["S3"]
    many = summary(BATCH, ("x", [f"S{n}" for n in range(100, 150)]))
    assert (len(many["statements"][0]["unknown_labels"]), many["dropped"]["unknown_label"]) == (20, 50)


@pytest.mark.parametrize("quoted", [
    '"{}"', "“{}”", "„{}“", "„{}”", "”{}”", "»{}«", "«{}»", "« {} »", "‹{}›", "›{}‹", "「{}」", "『{}』",
    "‚{}‘", "‘{}’", "'{}'", "＂{}＂"])
def test_quotations_in_any_marks_and_across_lines_are_checked(quoted: str) -> None:
    for words, status in (("All 22 pallets accounted", "referenced"),
                          ("all of it was stolen", "quote_not_found"),
                          ("All 22 pallets\naccounted", "referenced"),
                          ("all of it\nwas stolen", "quote_not_found")):
        (made,) = summary(BATCH, (f"Er schrieb {quoted.format(words)}, sagt er.", ["S1"]))["statements"]
        assert (made["status"], made["marks_without_partner"]) == (status, 0), words
    (made,) = summary(BATCH, (f"Er schrieb {quoted.format('kurz')}.", ["S1"]))["statements"]
    assert (made["status"], made["quotes_too_short"]) == ("referenced", 1)


@pytest.mark.parametrize(("text", "found", "alone"), [
    ("the boys' records don't say", [], 0), ("a 5\" pipe says \"All of it\"", ["All of it"], 0),
    ("he said 'I don't know' twice", ["I don't know"], 0), ("‘I don’t know’ he said", ["I don’t know"], 0),
    ('he said "all of it and left', [], 1), ("he said »all of it", [], 1), ("he said 'all of it", [], 1),
    ("he said “all” and “it", ["all"], 1), ("»a« und »b«", ["a", "b"], 0), ('"a" and "b"', ["a", "b"], 0)])
def test_which_words_are_quotations(text: str, found: list[str], alone: int) -> None:
    assert checks.quotations(text) == (found, alone)


def test_a_reply_of_marks_only_takes_no_long_time() -> None:
    import time
    began = time.monotonic()
    for text in ("'a " * 340, "‘a’b" * 250, '"' * 1000, "»" * 999, "'a'a" * 250):
        summary(given("x" * 8000), *[(text, ["S1"])] * 20)
    pairs(given("a" * 8000), *[("S1", "a" * 4000, "S1", "a b" * 2000, "")] * 15)
    assert time.monotonic() - began < 20
