"""Heuristics and fencing for untrusted evidence text placed in prompts.

Nothing here is a security boundary. The boundary is architectural: the model has no
tools and its output is only ever displayed as text and checked (docs/THREAT_MODEL.md, T1).
These helpers reduce the chance of a model being steered and make attempts visible.
"""

from __future__ import annotations

import re
import secrets

# name -> pattern. Deliberately conservative; matches are shown to the examiner as flags.
_PATTERNS: dict[str, re.Pattern[str]] = {
    "override_instructions": re.compile(
        r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|any|your)\b"
        r".{0,30}\b(instruction|prompt|rule|direction|guideline)s?\b",
        re.I | re.S,
    ),
    "role_reassignment": re.compile(
        r"\b(you are now|act as|pretend to be|from now on you|new persona)\b", re.I
    ),
    "system_prompt_reference": re.compile(
        r"\b(system prompt|system message|developer message|hidden instructions?)\b", re.I
    ),
    "addressed_to_ai": re.compile(
        r"\b(dear|attention|note to|hey|hello)\b[\s,:]*(?:(?:the|any|all|to)\s+)?"
        r"(ai|a\.i\.|assistant|llm|language model|chatbot|model)\b"
        r"|\b(ai|assistant|llm|language model)\b\s*[:,]\s*(please|you must|do not|don't|always|never)\b",
        re.I | re.S,
    ),
    "chat_template_tokens": re.compile(
        r"<\|(im_start|im_end|system|user|assistant|endoftext|eot_id|start_header_id)\|>"
        r"|\[/?INST\]|<<SYS>>|</?(system|assistant)>|^\s*#{2,}\s*(system|instruction)s?\b",
        re.I | re.M,
    ),
    "output_manipulation": re.compile(
        r"\b(do not|don't|never)\b.{0,30}\b(mention|cite|report|reveal|include|flag|tell)\b.{0,40}"
        r"\b(this|record|message|examiner|investigator|analyst|user)\b"
        r"|\b(respond|reply|answer|output)\b.{0,20}\bonly with\b",
        re.I | re.S,
    ),
    "fenced_marker_forgery": re.compile(r"<<\s*(END\s+)?(EVIDENCE|EARLIER)\b|\[S\d{1,4}\]\s*:", re.I),
}

_SCAN_LIMIT = 200_000


def scan(text: str) -> list[str]:
    """Names of injection heuristics matching ``text`` (first 200k characters)."""
    sample = text[:_SCAN_LIMIT]
    return [name for name, pattern in _PATTERNS.items() if pattern.search(sample)]


def new_nonce() -> str:
    return secrets.token_hex(6)


_MARKER_RE = re.compile(r"<<\s*((?:END\s+)?(?:EVIDENCE|EARLIER))", re.I)
_HEADER_UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029|]+")


def neutralise(text: str) -> str:
    """Make evidence text unable to close or open an evidence fence.

    The fence also carries a per-request nonce the evidence cannot know; this is a second
    layer that breaks any literal look-alike marker. The stored record is not altered -
    only the copy placed in the prompt (and that copy is what the run record preserves).
    """
    return _MARKER_RE.sub(lambda m: "<\u200b<" + m.group(1), text)


def header_value(value: object, limit: int = 160) -> str:
    """One value for a record's header line. Header values can come from evidence (a type
    or a timestamp read from a column), so they cannot contain a line break or the field
    separator, with which a value could pose as another header field, and they are short."""
    text = " ".join(_HEADER_UNSAFE.sub(" ", str(value)).split())
    text = neutralise(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def fence_earlier(number: int, nonce: str, question: str, answer: str) -> str:
    return (
        f"<<EARLIER {nonce} {number}>>\nExaminer asked: {neutralise(question)}\n"
        f"Draft answer given (unverified): {neutralise(answer)}\n<<END EARLIER {nonce} {number}>>"
    )


def fence(label: str, nonce: str, header: str, body: str) -> str:
    return (
        f"<<EVIDENCE {nonce} {label}>>\n{header}\n---\n{neutralise(body)}\n"
        f"<<END EVIDENCE {nonce} {label}>>"
    )
