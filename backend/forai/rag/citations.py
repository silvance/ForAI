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
from typing import Any

# Labels are ASCII only: "S" or "s" and ASCII digits. Look-alike letters and digits from
# other scripts are not labels.
_L = r"[Ss][0-9]{1,4}"
CITE_RE = re.compile(rf"[\[【]\s*({_L}(?:\s*(?:[,;]|-|–|to)\s*{_L})*)\s*[\]】]")
_LABEL_RE = re.compile(r"[Ss]([0-9]{1,4})")
_RANGE_RE = re.compile(r"[Ss]([0-9]{1,4})\s*(?:-|–|to)\s*[Ss]([0-9]{1,4})")
# Where a sentence may end: Western punctuation followed by space; CJK punctuation with or
# without space; a full stop run straight into a capitalised word or a citation; and a
# semicolon (used only when a citation comes before it, see _spans).
_SENT_END = re.compile(
    r"[.!?]+[\"'”’)\]】»]*\s+(?=\S)"
    r"|[。！？]+[\"'”’)\]】」』]*\s*(?=\S)"
    r"|(?<=[a-z0-9\]】\"”’)])\.(?=[A-Z\[【])"
    r"|;\s+(?=\S)")
# Abbreviations after which a full stop is not the end of a sentence. Those in the second
# group often do end one ("... at 10 p.m. The van left"), so they only count when the next
# word starts in lower case or with a digit.
_ABBR_ALWAYS = re.compile(r"(?:\b(?:e\.g|i\.e|vs|Dr|Mr|Mrs|Ms|Jr|Sr|St))\.$")
_ABBR_IF_CONTINUES = re.compile(r"(?:\b(?:etc|approx|Inc|Ltd|[Nn]os?|a\.m|p\.m|U\.S|U\.K))\.$")
# An initial before a name ("signed by M. Voss", "J. K. Okafor"): a single capital, then a
# capitalised word that is not one of the words sentences usually start with. Seen with a
# real model, where the split left half a cited sentence marked as unsupported.
_INITIAL = re.compile(r"(?:^|[\s(\[\"“'‘])[A-Z]\.$")
_NEXT_WORD = re.compile(r"[A-Z][^\W\d_]*")
_SENTENCE_STARTERS = frozenset(
    "A An And At But By For He Her His However I If In It Its No On One She So That The Their Then "
    "There These They This Those To We When You".split())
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
    return re.sub(r"[ \t]+([.,;])", r"\1", CITE_RE.sub("", text)).strip()


def _labels(group: str) -> list[str]:
    labels: list[str] = []
    consumed: list[tuple[int, int]] = []
    for m in _RANGE_RE.finditer(group):
        lo, hi = int(m.group(1)), int(m.group(2))
        consumed.append(m.span())
        if lo <= hi and hi - lo <= 50:
            labels.extend(f"S{n}" for n in range(lo, hi + 1))
        else:
            labels.extend([f"S{lo}", f"S{hi}"])
    for m in _LABEL_RE.finditer(group):
        if not any(a <= m.start() < b for a, b in consumed):
            labels.append(f"S{int(m.group(1))}")
    seen: list[str] = []
    for label in labels:
        if label not in seen:
            seen.append(label)
    return seen


def _quote_text(match: re.Match[str]) -> str:
    return next(group for group in match.groups() if group is not None)


def _spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for line in re.finditer(r"[^\n]*\n?", text):
        if not line.group(0):
            continue
        base, content = line.start(), line.group(0)
        last = 0
        quoted = [q.span() for q in _QUOTE_RE.finditer(content)]
        for m in _SENT_END.finditer(content):
            head = content[last:m.start() + 1]
            following = content[m.end():m.end() + 1]
            if m.group(0).startswith(";"):
                # "A [S1]; B." - the part after the semicolon needs its own reference.
                # "A; B [S1]." - one statement with one reference.
                if not CITE_RE.search(head):
                    continue
            elif _ABBR_ALWAYS.search(head) or (
                    _ABBR_IF_CONTINUES.search(head)
                    and (following.islower() or following.isdigit())):
                continue
            elif _INITIAL.search(head) and "." in m.group(0)[:1]:
                word = _NEXT_WORD.match(content, m.end())
                if word and word.group(0) not in _SENTENCE_STARTERS:
                    continue
            # A full stop inside a quotation does not end the sentence that quotes it.
            if any(a < m.start() and m.end() < b for a, b in quoted):
                continue
            spans.append((base + last, base + m.end()))
            last = m.end()
        if last < len(content):
            spans.append((base + last, base + len(content)))
    # A citation written after the full stop belongs to the sentence before it.
    fixed: list[tuple[int, int]] = []
    for start, end in spans:
        lead = _LEADING_CITES.match(text[start:end]) if fixed else None
        same_line = fixed and "\n" not in text[fixed[-1][0]:fixed[-1][1]]
        if lead and same_line:
            fixed[-1] = (fixed[-1][0], start + lead.end())
            start += lead.end()
        if end > start:
            fixed.append((start, end))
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
        labels: list[str] = []
        for m in CITE_RE.finditer(body):
            for label in _labels(m.group(1)):
                if label not in labels:
                    labels.append(label)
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
