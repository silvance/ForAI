"""What the server can check of a model's reply about documents: that a label was issued
for the request, and that the words quoted stand in the record named for them.

Every statement and pair the model wrote is kept, with what was found for it. Two things
leave an entry out, and both are counted: that it has nothing in it, and that there are
more entries than are kept. What is longer than is kept is cut and says so. Nothing here
says whether a statement is true or whether two records contradict each other.

Quotations are compared by a rule of their own, stricter than the one for answers in chat
(``citations.check_quotes``): there a quotation adds to a sentence, here it is all that
ties a pair to its records, and "16 pallets" must not be found in "116 pallets".
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from forai.rag import citations, guard, structured

MAX_STATEMENTS = 80
MAX_ITEMS = 60
MAX_STATEMENT = 1000
MAX_QUOTE = 600
MAX_ABOUT = 200
MAX_LABEL = 40               # of a label that is none, as it is shown
MAX_LABELS_NAMED = 20        # such labels named with one statement; all are counted
MIN_QUOTE = 8                # characters; a shorter quotation is not looked for

NOT_A_FINDING = ("A model listed these. It can miss what contradicts and list what does not; that two "
                 "quotations stand in their records does not mean that they contradict each other. "
                 "Records it was not given were not compared.")
_COMPARED = (
    f"A quotation of fewer than {MIN_QUOTE} characters is too short to check. A longer one is found "
    "where it stands as whole words and whole numbers in the text of a record as it was given to the "
    "model. Letter case, the amount of white space and control characters make no difference, nor "
    "does whether an accented letter is stored as one character or as two (Unicode NFC); left aside "
    "are punctuation and quotation marks at the ends of the quotation and the marks the workbench "
    "puts on the lines of a record. In scripts written without spaces between words it is not looked "
    "at where a word begins or ends.")


# The structure asked of the model names every field as required; the reader below still
# takes a reply without them (and shows it as one without a quotation). A small real model
# under a required structure wrote exactly the required fields: asked for quotations that
# it was free to leave out, it left out every one.
def _all_required(*names: str) -> ConfigDict:
    return ConfigDict(json_schema_extra={"required": list(names)})


class Statement(BaseModel):
    model_config = _all_required("text", "labels")
    text: str
    labels: list[str] = Field(default_factory=list)


class SummaryReply(BaseModel):
    statements: list[Statement]


class Pair(BaseModel):
    model_config = _all_required("first_label", "first_quote", "second_label", "second_quote", "about")
    first_label: str
    first_quote: str = ""
    second_label: str
    second_quote: str = ""
    about: str = ""


class ContradictionsReply(BaseModel):
    items: list[Pair]


# --- a model's words, as they are kept -----------------------------------------------------------

# Control characters that are not white space (those are \t \n \v \f \r, \x1c to \x1f and \x85).
_CONTROL = re.compile(r"[\x00-\x08\x0e-\x1b\x7f-\x84\x86-\x9f]")
_SHOWN_AS_SPACE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def _kept(text: str, limit: int) -> tuple[str, bool]:
    """A model's words without control characters, as many as are kept, and whether that
    left some out."""
    text = _SHOWN_AS_SPACE.sub(" ", text).strip()
    return text[:limit], len(text) > limit


_LABEL = re.compile(r"[Ss][0-9]{1,4}")


def label_of(given: str) -> str:
    """The label meant by what a model wrote for one: brackets around it, punctuation after
    it and the case of its "S" aside. Letters and digits are ASCII only, so that a
    look-alike of another script is not taken for a label. "" when it is none."""
    label = given.strip().strip("[](){}<>【】").rstrip(".,;:").strip("[](){}<>【】 ")
    return label.upper() if _LABEL.fullmatch(label) else ""


def _label_shown(given: str) -> str:
    label, cut = _kept(" ".join(given.split()), MAX_LABEL)
    return label + "…" if cut else label


# --- comparing a quotation with a record ---------------------------------------------------------

_DOUBLE = "\"＂“”„‟"
_MARKS = _DOUBLE + "«»‹›「」『』‚‘’'"
_ENDS = " .,;:!?…" + _MARKS
# The mark on every line of a fenced record, where a model copied it with the words: at the
# beginning of a line, or after any white space (a model may write a line break as a space).
_MARK = re.escape(guard.LINE_MARK.strip())
_LINE_MARKS = (re.compile(rf"(^|\n){_MARK}(?: |$)", re.M), re.compile(rf"(^|\s){_MARK}(?: |$)", re.M))
# Scripts written without spaces between words: Thai to Myanmar, Khmer, and the Chinese and
# Japanese blocks. Korean is written with spaces.
_UNSPACED = re.compile("[\u0e00-\u109f\u1780-\u17ff\u2e80-\u2fdf\u3005-\u3007\u3040-\u30ff\u3400-\u4dbf"
                       "\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003ffff]")


def _folded(text: str, control: str) -> str:
    """``text`` as it is compared, with ``control`` in the place of a control character. What
    ``guard.neutralise`` does to the copy given to a model makes no difference: the character
    it inserts is dropped, and NUL is the symbol it writes."""
    text = _CONTROL.sub(control, text.replace("\x00", "\u2400").replace("\u200b", ""))
    text = unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())
    return " ".join(text.split())


def _in_a_word(ch: str) -> bool:
    return ch.isalnum() or unicodedata.category(ch).startswith("M")


def _goes_on(text: str, inside: int, outside: int) -> bool:
    """Whether the word or number at one end of a quotation goes on outside it: "16" in
    "116", and "500" in "1,500"."""
    if not 0 <= outside < len(text):
        return False
    last, following = text[inside], text[outside]
    if _in_a_word(last) and _in_a_word(following):
        return not (_UNSPACED.match(last) or _UNSPACED.match(following))
    beyond = 2 * outside - inside
    return (last.isdigit() and following in ".,'’" and 0 <= beyond < len(text)
            and text[beyond].isdigit())


def _stands_whole(needle: str, text: str) -> bool:
    at = text.find(needle)
    while at >= 0:
        end = at + len(needle)
        if not _goes_on(text, at, at - 1) and not _goes_on(text, end - 1, end):
            return True
        at = text.find(needle, at + 1)
    return False


class Quotable:
    """The texts of the records of a request, folded once each."""

    def __init__(self, batch: list[structured.Record]) -> None:
        self._records = {record.label: record.text for record in batch}
        self._folded: dict[tuple[str, str], str] = {}

    def __contains__(self, label: str) -> bool:
        return label in self._records

    def labels(self) -> list[str]:
        return list(self._records)

    def _text(self, label: str, control: str) -> str:
        if (label, control) not in self._folded:
            self._folded[label, control] = _folded(self._records[label], control)
        return self._folded[label, control]

    def status(self, quote: str, labels: list[str]) -> str:
        """"found", "not_found" or "too_short", for words quoted from one of ``labels``."""
        unmarked = [mark.sub(r"\1", quote) for mark in _LINE_MARKS]
        if len(_folded(unmarked[-1], "").strip(_ENDS)) < MIN_QUOTE:
            return "too_short"
        # A model leaves a control character out, copies it, or writes a space for it; and the
        # character of the line mark can be one of the record's own.
        for control in ("", " "):
            for words in dict.fromkeys((quote, *unmarked)):
                needle = _folded(words, control).strip(_ENDS)
                if any(_stands_whole(needle, self._text(label, control)) for label in labels):
                    return "found"
        return "not_found"


# Quotations inside a sentence. A straight mark opens one only where no word or number
# stands before it (5" is a length, don't a word); a line break does not end one.
_QUOTED = re.compile(
    rf"(?:(?<!\w)[\"＂]|[“”„‟])([^{_DOUBLE}]+)[{_DOUBLE}]"
    r"|[«»]([^«»]+)[«»]|[‹›]([^‹›]+)[‹›]"
    r"|「([^「」]+)」|『([^『』]+)』"
    r"|[‚‘]((?:[^‚‘’]|’(?=\w))+)[‘’](?!\w)"
    r"|(?<!\w)'((?:[^']|'(?=\w))+)'(?!\w)")
_ALONE = re.compile(r"(?<![0-9])[\"＂]|[“”„‟«»‹›「」『』‚‘]|(?<!\w)'(?=\w)")


def quotations(text: str) -> tuple[list[str], int]:
    """The quotations in a sentence, and how many quotation marks have no partner: what such
    a mark opens cannot be checked, and is counted."""
    found = [next(group for group in match.groups() if group is not None)
             for match in _QUOTED.finditer(text)]
    return found, len(_ALONE.findall(_QUOTED.sub(" ", text)))


# --- the two kinds of reply ----------------------------------------------------------------------


def check_summary(batch: list[structured.Record], reply: SummaryReply) -> dict[str, Any]:
    """Keep every statement the model made, and say of each what could be checked."""
    texts = Quotable(batch)
    dropped = {"unknown_label": 0, "empty": 0, "over_limit": 0}
    statements: list[dict[str, Any]] = []
    used: set[str] = set()
    for entry in reply.statements:
        text, cut = _kept(entry.text, MAX_STATEMENT)
        if not text:
            dropped["empty"] += 1
            continue
        if len(statements) >= MAX_STATEMENTS:
            dropped["over_limit"] += 1
            continue
        labels: list[str] = []
        unknown: list[str] = []
        # A label the model wrote into the sentence itself counts when nothing stands behind it.
        inside = [f"S{int(number)}" for group in citations.CITE_RE.findall(text)
                  for number in re.findall(r"[Ss]([0-9]{1,4})", group)]
        for given in [*entry.labels, *(label for label in inside if label not in texts)]:
            label = label_of(given)
            kept, shown = (labels, label) if label in texts else (unknown, _label_shown(given))
            if shown not in kept:
                kept.append(shown)
        dropped["unknown_label"] += len(unknown)
        used.update(labels)
        quoted, alone = quotations(text)
        found = [(quote, texts.status(quote, labels)) for quote in quoted] if labels else []
        missing = [quote for quote, status in found if status == "not_found"]
        statements.append({
            "text": text, "cut": cut, "labels": labels, "unknown_labels": unknown[:MAX_LABELS_NAMED],
            "status": ("unreferenced" if not labels else "quote_not_found" if missing else
                       "partly_unsupplied" if unknown else "referenced"),
            "unverified_quotes": missing,
            # With no record to look in, no quotation was checked.
            "quotes_too_short": sum(1 for _, status in found if status == "too_short"),
            "quotes_without_record": 0 if labels else len(quoted),
            "marks_without_partner": alone})
    names = ("referenced", "partly_unsupplied", "unreferenced", "quote_not_found")
    return {"statements": statements, "dropped": dropped,
            "summary": {**{name: sum(1 for s in statements if s["status"] == name) for name in names},
                        "statements": len(statements),
                        "quotes_not_found": sum(len(s["unverified_quotes"]) for s in statements),
                        "quotes_too_short_to_check": sum(s["quotes_too_short"] for s in statements),
                        "quotes_without_record": sum(s["quotes_without_record"] for s in statements),
                        "marks_without_partner": sum(s["marks_without_partner"] for s in statements)},
            "unused_labels": [label for label in texts.labels() if label not in used],
            "method": ("A reference is accepted when its label was issued for this request. Words between "
                       f"quotation marks are looked for in the records a statement names. {_COMPARED} "
                       "None of this shows that a record supports the statement.")}


def check_contradictions(batch: list[structured.Record], reply: ContradictionsReply) -> dict[str, Any]:
    """Keep every pair the model listed, and say of each what could be checked: whether
    both labels were issued, and whether each quotation stands in the record it is said to
    be from. Whether the two contradict each other is not checked and cannot be."""
    texts = Quotable(batch)
    dropped = {"empty": 0, "over_limit": 0}
    items: list[dict[str, Any]] = []
    for entry in reply.items:
        about, cut = _kept(" ".join(entry.about.split()), MAX_ABOUT)
        sides = []
        for given, quoted in ((entry.first_label, entry.first_quote),
                              (entry.second_label, entry.second_quote)):
            label = label_of(given)
            quote, quote_cut = _kept(quoted, MAX_QUOTE)
            cut = cut or quote_cut
            supplied = label in texts
            sides.append({"label": label if supplied else "",
                          "given_label": label if supplied else _label_shown(given), "quote": quote,
                          # The whole quotation is looked for, also where less of it is kept.
                          "quote_status": ("unknown_label" if not supplied else "no_quote" if not quote
                                           else texts.status(quoted, [label]))})
        if not about and not any(side["quote"] or side["given_label"] for side in sides):
            dropped["empty"] += 1
            continue
        if len(items) >= MAX_ITEMS:
            dropped["over_limit"] += 1
            continue
        found = [side["quote_status"] for side in sides]
        status = ("unreferenced" if "unknown_label" in found else
                  "same_record" if sides[0]["label"] == sides[1]["label"] else
                  "quote_not_found" if "not_found" in found or "no_quote" in found else
                  "quote_too_short" if "too_short" in found else "quotes_found")
        items.append({"about": about, "cut": cut, "first": sides[0], "second": sides[1], "status": status})
    names = ("quotes_found", "quote_not_found", "quote_too_short", "same_record", "unreferenced")
    each = [side["quote_status"] for item in items for side in (item["first"], item["second"])]
    return {"items": items, "dropped": dropped,
            "summary": {**{name: sum(1 for i in items if i["status"] == name) for name in names},
                        "items": len(items),
                        # Of single quotations, whatever the status of their pair.
                        "quotes_not_found": each.count("not_found"),
                        "quotes_too_short_to_check": each.count("too_short"),
                        "quotes_not_given": each.count("no_quote")},
            "method": ("A pair is listed as the model gave it. Each quotation is looked for in the record it "
                       f"is said to be from. {_COMPARED} Whether the two records contradict each other is "
                       "not checked.")}
