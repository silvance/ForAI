"""Programmatic validation of citations in model output.

The model is never trusted to maintain references. It is given labels that exist for one
request only; this module checks every label it used against the passages that were
actually supplied, and checks quotations verbatim against the cited passages.

A valid citation means the model pointed at a record it was given. It does not establish
that the record supports the statement; that judgement is the examiner's.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from typing import Any

# Labels are ASCII only: "S" or "s" and ASCII digits. Look-alike letters and digits from
# other scripts are not labels.
_L = r"[Ss][0-9]{1,4}"
CITE_RE = re.compile(rf"[\[【]\s*({_L}(?:\s*(?:[,;]|-|–|to)\s*{_L})*)\s*[\]】]")
_LABEL_RE = re.compile(r"[Ss]([0-9]{1,4})")
_RANGE_RE = re.compile(r"[Ss]([0-9]{1,4})\s*(?:-|–|to)\s*[Ss]([0-9]{1,4})")
# Where a sentence may end: Western punctuation followed by space; CJK punctuation with or
# without space; a full stop run straight into a capitalised word or a citation; and a
# semicolon (used only when a citation comes before it, see _spans). A run of punctuation is
# looked at from its first character only: what a model writes is untrusted, and an answer
# of nothing but full stops, tried from each of them, stopped the server for minutes.
_SENT_END = re.compile(
    r"(?<![.!?])[.!?]+[\"'”’)\]】»]*\s+(?=\S)"
    r"|(?<![。！？])[。！？]+[\"'”’)\]】」』]*\s*(?=\S)"
    r"|(?<=[a-z0-9\]】\"”’)])\.(?=[A-Z\[【])"
    r"|;\s+(?=\S)")
# Abbreviations after which a full stop is not the end of a sentence. Those in the second
# group often do end one ("... at 10 p.m. The van left"), so they only count when the next
# word starts in lower case or with a digit.
_ABBR_ALWAYS = re.compile(r"(?:\b(?:e\.g|i\.e|vs|Dr|Mr|Mrs|Ms|Jr|Sr|St))\.$")
_ABBR_IF_CONTINUES = re.compile(r"(?:\b(?:etc|approx|Inc|Ltd|[Nn]os?|a\.m|p\.m|U\.S|U\.K))\.$")
# An initial before a name ("signed by M. Voss", "J. K. Okafor"). Seen with a real model,
# where the split left half a cited sentence marked as unsupported. The opposite mistake is
# the worse one - "copied to drive E. Voss was not present [S1]" read as one cited sentence
# would hide a statement that has no source - so a full stop after a single capital is kept
# as the end of the sentence unless the words around it look like a name: another initial
# beside it, or before it nothing, an opening bracket or one of the few words that
# introduce a person, and after it a capitalised word that sentences do not usually start
# with.
_INITIAL = re.compile(r"(?:^|[\s(\[\"“'‘])[A-Z]\.$")
_ANOTHER_INITIAL = re.compile(r"(?:^|[\s(\[\"“'‘])[A-Z]\.$")
_NEXT_INITIAL = re.compile(r"[A-Z]\.(?:\s|$)")
_NEXT_WORD = re.compile(r"[A-Z][^\W\d_]*")
_BEFORE_A_NAME = frozenset("by from to with and or of for between named called".split())
_SENTENCE_STARTERS = frozenset(
    "A According After All Also Although An And Another Are As At Based Because Before Both But By "
    "During Each Every For From He Hence Her Here His How However I If In Interpretation Is It Its "
    "Later Most My Neither No Nobody None Nor Not Nothing Now Of On Once One Only Or Other Our "
    "Records She Since So Some Still That The Their Then There Therefore These They This Those "
    "Three Thus To Two Was We Were What When Where While Who Why With Yet You Your".split())


_TAIL = 40        # characters before a full stop that are looked at to tell what it ends


def _initial_of_a_name(content: str, last: int, end: int, after: int) -> bool:
    """Whether the full stop before ``end`` follows an initial of a name, not a sentence;
    the sentence began at ``last``."""
    if not _INITIAL.search(content[max(last, end - _TAIL):end]):
        return False
    if _NEXT_INITIAL.match(content, after):
        return True          # "J. K. Okafor": the first of several initials
    word = _NEXT_WORD.match(content, after)
    if not word or word.group(0) in _SENTENCE_STARTERS:
        return False
    stop = end - 2
    while stop > last and content[stop - 1].isspace():
        stop -= 1
    before = content[max(last, stop - _TAIL):stop]
    if not before or before[-1] in "([\"“'‘" or _ANOTHER_INITIAL.search(before):
        return True
    words = re.findall(r"[^\W\d_]+", before[-24:])
    return bool(words) and before[-1].isalpha() and words[-1].lower() in _BEFORE_A_NAME


# Quotation styles: "..." “...” „...“ «...» 「...」 『...』 ‘...’ and '...' (the last only
# where the marks are not apostrophes inside or at the end of a word).
_QUOTE_RE = re.compile(
    r"[\"“„]([^\"“”„\n]+)[\"”“]"
    r"|«\s?([^«»\n]+?)\s?»"
    r"|「([^「」\n]+)」|『([^『』\n]+)』"
    r"|‘([^‘’\n]+)’(?![^\W\d_])"
    r"|(?<![^\s(\[])'([^'\n]+)'(?![^\W\d_])")
_LEADING_CITES = re.compile(r"\s*(?:" + CITE_RE.pattern + r"\s*)+[.;,]?\s*")
_MIN_QUOTE = 8


def strip_citations(text: str) -> str:
    return re.sub(r"(?<![ \t])[ \t]+([.,;])", r"\1", CITE_RE.sub("", text)).strip()


def _labels(group: str) -> list[str]:
    """The labels of one citation, each once: those of its ranges, then the others."""
    ranges = list(dict.fromkeys((int(m.group(1)), int(m.group(2))) for m in _RANGE_RE.finditer(group)))
    numbers: dict[int, None] = {}
    for lo, hi in ranges:
        numbers.update(dict.fromkeys(range(lo, hi + 1) if lo <= hi and hi - lo <= 50 else (lo, hi)))
    # (Ranges and single labels are separate parts of the citation, so what is left when
    # the ranges are taken out are the others.)
    numbers.update(dict.fromkeys(int(m.group(1)) for m in _LABEL_RE.finditer(_RANGE_RE.sub(" ", group))))
    return [f"S{number}" for number in numbers]


def _quote_text(match: re.Match[str]) -> str:
    return next(group for group in match.groups() if group is not None)


def _spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for line in re.finditer(r"[^\n]*\n?", text):
        if not line.group(0):
            continue
        base, content = line.start(), line.group(0)
        last = 0
        # Both are looked up by position: an answer can hold as many of them as sentences.
        quoted = [q.span() for q in _QUOTE_RE.finditer(content)]
        quote_starts = [a for a, _ in quoted]
        cites = [c.span() for c in CITE_RE.finditer(content)]
        cite_starts = [a for a, _ in cites]
        for m in _SENT_END.finditer(content):
            end = m.start() + 1
            tail = content[max(last, end - _TAIL):end]
            following = content[m.end():m.end() + 1]
            if m.group(0).startswith(";"):
                # "A [S1]; B." - the part after the semicolon needs its own reference.
                # "A; B [S1]." - one statement with one reference.
                first = bisect_left(cite_starts, last)
                if first == len(cites) or cites[first][1] > end:
                    continue
            elif _ABBR_ALWAYS.search(tail) or (
                    _ABBR_IF_CONTINUES.search(tail)
                    and (following.islower() or following.isdigit())):
                continue
            elif "." in m.group(0)[:1] and _initial_of_a_name(content, last, end, m.end()):
                continue
            # A full stop inside a quotation does not end the sentence that quotes it.
            around = bisect_left(quote_starts, m.start()) - 1
            if around >= 0 and m.end() < quoted[around][1]:
                continue
            spans.append((base + last, base + m.end()))
            last = m.end()
        if last < len(content):
            spans.append((base + last, base + len(content)))
    # A citation written after the full stop belongs to the sentence before it.
    fixed: list[tuple[int, int]] = []
    line_ended = False             # whether the last of ``fixed`` holds a line break
    for start, end in spans:
        lead = _LEADING_CITES.match(text, start, end) if fixed and not line_ended else None
        if lead:
            fixed[-1] = (fixed[-1][0], lead.end())
            line_ended = "\n" in lead.group(0)
            start = lead.end()
        if end > start:
            fixed.append((start, end))
            line_ended = "\n" in text[start:end]
    return fixed


def _normalise(text: str) -> str:
    # Zero-width characters are dropped: the workbench inserts one to break control
    # tokens in the copy of a record given to the model (rag/guard.py).
    text = unicodedata.normalize("NFKC", text.replace("\u200b", "")).casefold()
    for mark in "’‘":
        text = text.replace(mark, "'")
    for mark in "“”„«»「」『』":
        text = text.replace(mark, '"')
    return re.sub(r"\s+", " ", text).strip()


def stands_in(quote: str, text: str) -> bool:
    """Whether ``quote`` stands in ``text``, ignoring letter case, spacing and the kind of
    quotation mark - the same comparison as for quotations in answers."""
    needle = _normalise(quote)
    return bool(needle) and needle in _normalise(text)


def check_quotes(text: str, cited: dict[str, str]) -> dict[str, Any]:
    """Quotations in ``text`` against the texts it cites (``label -> text``): which of those
    long enough to check are found in none of them, and how many were too short to check."""
    normalised = {label: _normalise(body) for label, body in cited.items()}
    not_found: list[str] = []
    checked = too_short = 0
    for match in _QUOTE_RE.finditer(text):
        quoted = _quote_text(match)
        needle = _normalise(quoted).strip(" .,;:!?…\"'")
        if len(needle) < _MIN_QUOTE:
            too_short += len(needle) >= 2
            continue
        checked += 1
        if not any(needle in body for body in normalised.values()):
            not_found.append(quoted)
    return {"checked": checked, "not_found": not_found, "too_short": too_short}


def validate(text: str, passages: dict[str, str]) -> dict[str, Any]:
    """Classify each sentence of ``text`` against the supplied ``label -> passage`` map."""
    normalised = {label: _normalise(body) for label, body in passages.items()}
    segments: list[dict[str, Any]] = []
    used: dict[str, int] = {}
    invalid: dict[str, int] = {}
    quotes: list[dict[str, Any]] = []
    counts = {"cited": 0, "uncited": 0, "invalid_citation": 0, "quote_not_found": 0}
    unchecked = 0

    for start, end in _spans(text):
        body = text[start:end]
        labels = list(dict.fromkeys(label for m in CITE_RE.finditer(body) for label in _labels(m.group(1))))
        valid = [label for label in labels if label in passages]
        bad = [label for label in labels if label not in passages]
        for label in valid:
            used[label] = used.get(label, 0) + 1
        for label in bad:
            invalid[label] = invalid.get(label, 0) + 1

        plain = CITE_RE.sub("", body)
        if sum(ch.isalnum() for ch in plain) < 3:
            status = "structure"
        elif bad:
            status = "invalid_citation"
        elif not labels:
            status = "uncited"
        else:
            status = "cited"

        quote_problems = []
        if status == "cited":
            for q in _QUOTE_RE.finditer(plain):
                quoted_text = _quote_text(q)
                needle = _normalise(quoted_text).strip(" .,;:!?…\"'")
                if len(needle) < _MIN_QUOTE:
                    if len(needle) >= 2:
                        unchecked += 1
                    continue
                found_in = [label for label in valid if needle in normalised[label]]
                record = {"quote": quoted_text, "cited": valid, "found_in": found_in,
                          "verified": bool(found_in)}
                quotes.append(record)
                if not found_in:
                    quote_problems.append(quoted_text)
            if quote_problems:
                status = "quote_not_found"
        if status in counts:
            counts[status] += 1
        segments.append({"start": start, "end": end, "text": body, "status": status,
                         "labels": valid, "invalid_labels": bad,
                         "unverified_quotes": quote_problems})

    statements = sum(counts.values())
    return {
        "segments": segments,
        "used_labels": used,
        "invalid_labels": invalid,
        "unused_labels": [label for label in passages if label not in used],
        "quotes": quotes,
        "summary": {**counts, "statements": statements,
                    "supported": counts["cited"],
                    "unsupported": statements - counts["cited"],
                    "quotes_too_short_to_check": unchecked},
        "method": ("Labels are checked against the passages supplied for this run; quotations "
                   f"of {_MIN_QUOTE}+ characters are checked verbatim (ignoring case and spacing) "
                   "against the cited passages; shorter ones are counted but not checked. This "
                   "does not verify that a cited record supports the statement."),
    }
