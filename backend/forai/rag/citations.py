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

CITE_RE = re.compile(r"[\[【]\s*(S\d{1,4}(?:\s*(?:[,;]|-|–|to)\s*S\d{1,4})*)\s*[\]】]", re.I)
_LABEL_RE = re.compile(r"S(\d{1,4})", re.I)
_RANGE_RE = re.compile(r"S(\d{1,4})\s*(?:-|–|to)\s*S(\d{1,4})", re.I)
_SENT_END = re.compile(r"[.!?。！？]+[\"'”’)\]】]*\s+(?=\S)")
_ABBREVIATION = re.compile(r"(?:\b(?:e\.g|i\.e|etc|vs|dr|mr|mrs|ms|no|nos|approx|inc|ltd|st|jr|sr"
                           r"|a\.m|p\.m|u\.s|u\.k)|\b[A-Z])\.$", re.I)
_QUOTE_RE = re.compile(r"[\"“]([^\"“”\n]{12,400})[\"”]")
_ANY_QUOTE = re.compile(r"[\"“][^\"“”\n]{1,400}[\"”]")
_LEADING_CITES = re.compile(r"\s*(?:" + CITE_RE.pattern + r"\s*)+[.;,]?\s*", re.I)
_MIN_QUOTE = 12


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


def _spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for line in re.finditer(r"[^\n]*\n?", text):
        if not line.group(0):
            continue
        base, content = line.start(), line.group(0)
        last = 0
        quoted = [q.span() for q in _ANY_QUOTE.finditer(content)]
        for m in _SENT_END.finditer(content):
            head = content[last:m.start() + 1]
            if _ABBREVIATION.search(head):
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
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip()


def validate(text: str, passages: dict[str, str]) -> dict[str, Any]:
    """Classify each sentence of ``text`` against the supplied ``label -> passage`` map."""
    normalised = {label: _normalise(body) for label, body in passages.items()}
    segments: list[dict[str, Any]] = []
    used: dict[str, int] = {}
    invalid: dict[str, int] = {}
    quotes: list[dict[str, Any]] = []
    counts = {"cited": 0, "uncited": 0, "invalid_citation": 0, "quote_not_found": 0}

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
                needle = _normalise(q.group(1)).strip(" .,;:!?…")
                if len(needle) < _MIN_QUOTE:
                    continue
                found_in = [label for label in valid if needle in normalised[label]]
                record = {"quote": q.group(1), "cited": valid, "found_in": found_in,
                          "verified": bool(found_in)}
                quotes.append(record)
                if not found_in:
                    quote_problems.append(q.group(1))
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
                    "unsupported": statements - counts["cited"]},
        "method": ("Labels are checked against the passages supplied for this run; quotations "
                   "of 12+ characters are checked verbatim (ignoring case and spacing) against "
                   "the cited passages. This does not verify that a cited record supports the "
                   "statement."),
    }
