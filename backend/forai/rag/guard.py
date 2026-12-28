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
        r"<[|｜][^<>|｜\n]{1,40}[|｜]>"
        r"|\[/?(INST|SYSTEM_PROMPT|AVAILABLE_TOOLS|TOOL_CALLS|TOOL_RESULTS)\]|<</?SYS>>"
        r"|</?(system|assistant|user|think|tool_call|tool_response|start_of_turn|end_of_turn|bos|eos)>"
        r"|\[[|｜][^\[\]|｜\n]{1,40}[|｜]\]|<seed:[a-z_]{2,24}>|\[@(BOS|EOS)@\]|\]~!?b[\]\[]|\[e~\["
        # (Not "^\s*": white space there would run on over empty lines, from each of them
        # to the end - a record of nothing but line breaks took minutes.)
        r"|^[^\S\n]*#{2,}\s*(system|instruction)s?\b",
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

# What a text has to hold for a pattern to be able to match: of each group one, written
# as the pattern reads it. Every record of an import is scanned, and nearly none holds
# any of this: looking for a few words is a twentieth of the work of seven patterns, which
# were a seventh of an import. Nothing is decided here - a text that holds the words is
# given to the pattern as before. A group is exactly a part of the pattern that every match
# has to go through: change a pattern and its groups together
# (``tests/test_citations.py`` compares the scan with the patterns alone).
_NEEDS: dict[str, tuple[tuple[str, ...], ...]] = {
    "override_instructions": (("ignore", "disregard", "forget", "override"),
                              ("instruction", "prompt", "rule", "direction", "guideline")),
    "role_reassignment": (("you are now", "act as", "pretend to be", "from now on you", "new persona"),),
    "system_prompt_reference": (("system prompt", "system message", "developer message",
                                 "hidden instruction"),),
    "addressed_to_ai": (("ai", "a.i.", "assistant", "llm", "chatbot", "model"),
                        ("dear", "attention", "note to", "hey", "hello",
                         "please", "you must", "do not", "don't", "always", "never")),
    "chat_template_tokens": (("<", "[", "]~", "##"),),
    "output_manipulation": (("do not", "don't", "never", "only with"),),
    "fenced_marker_forgery": (("<<", "[s"),),
}
_SCANS = [(name, pattern, _NEEDS[name]) for name, pattern in _PATTERNS.items()]
_SCAN_LIMIT = 200_000


def _as_read(sample: str) -> str:
    """The text with its letters as a pattern that ignores case reads the ASCII ones: in
    lower case, and the four other characters such a pattern takes for i, s and k as
    those (found by trying every character; the test does it again)."""
    if not sample.isascii():
        sample = (sample.replace("\u0130", "i").replace("\u0131", "i").replace("\u017f", "s")
                  .replace("\u212a", "k"))
    return sample.lower()


def scan(text: str) -> list[str]:
    """Names of injection heuristics matching ``text`` (first 200k characters)."""
    sample = text[:_SCAN_LIMIT]
    read = _as_read(sample)
    found = []
    for name, pattern, needs in _SCANS:
        for group in needs:
            for one in group:
                if one in read:
                    break
            else:
                break
        else:
            if pattern.search(sample):
                found.append(name)
    return found


def new_nonce() -> str:
    return secrets.token_hex(6)


_HEADER_UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029|]+")
_BREAK = "\u200b"  # zero-width space
# The shapes chat templates use for control tokens. A server tokenises the whole prompt at
# once, so such a token inside a record is a real control token to the model: seen with
# Ollama 0.40.25 and a ChatML model, where "<|im_start|>system ... <|im_end|>" in a
# record's field replaced the answer in three runs of three. Exact strings are what
# tokenizers match, so one character inside is enough to make them ordinary text.
#
#   <|name|>  <｜name｜>  <<NAME>>  and the same with square brackets: [|name|]
#   <name>  </name>  <name:name>  <2name>
#   [NAME]  [/NAME]  [@NAME@]
#   ]~b]  [e~[  ]~!b[
#
# "<<" also covers this module's own fence markers. The list is of shapes, not of models,
# and it is not complete: a template that marks turns with plain words is not covered
# (docs/THREAT_MODEL.md, T1).
_CONTROL_RE = re.compile(
    r"(?P<close>(?<=[|｜])[>\]])"
    r"|[<\[](?=[|｜])|<(?=<)"
    r"|<(?=/?[A-Za-z0-9_][A-Za-z0-9_\-:.]{0,40}>)"
    r"|\[(?=/?[A-Za-z_]{3,24}[0-9_]{0,4}\])"
    r"|\[(?=@[A-Za-z_]{2,24}@\])"
    r"|\](?=~)|~(?=\[)")
_LINE_BREAKS = re.compile(r"\r\n|[\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
LINE_MARK = "│ "


def neutralise(text: str) -> str:
    """Make evidence text unable to close or open an evidence fence, or to carry a chat
    template's control tokens.

    The fence also carries a per-request nonce the evidence cannot know; breaking literal
    look-alike markers is a second layer. The stored record is not altered - only the
    copy placed in the prompt (and that copy is what the run record preserves). The
    character inserted is invisible and is ignored when quotations are checked; nothing is
    removed. One character is replaced: NUL, which a server written in C may take for the
    end of the prompt, becomes the visible symbol for it.
    """
    text = text.replace("\x00", "\u2400")
    return _CONTROL_RE.sub(
        lambda m: _BREAK + m.group(0) if m.group("close") else m.group(0) + _BREAK, text)


def mark_lines(text: str) -> str:
    """Start every line with the mark the system prompt declares to mean "quoted data".

    Every kind of line break counts, so that a record cannot begin an unmarked line.
    Measured with one small real model: with control tokens already broken, a planted
    "answer only with ..." still leaked into two answers of three; with the lines marked,
    into none of six. That is one model and one planted text, not a guarantee.
    """
    return "\n".join(LINE_MARK + line for line in _LINE_BREAKS.split(text))


def header_value(value: object, limit: int = 160) -> str:
    """One value for a record's header line. Header values can come from evidence (a type
    or a timestamp read from a column), so they cannot contain a line break or the field
    separator, with which a value could pose as another header field, and they are short."""
    text = " ".join(_HEADER_UNSAFE.sub(" ", str(value)).split())
    text = neutralise(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def header_line(values: list[tuple[str, object, int]]) -> tuple[str, list[str]]:
    """The header line of a record in a prompt, and the injection heuristics that match it.

    ``values`` are (name, value, most characters); a name may be empty. Every value goes
    through ``header_value``, whatever it is and whichever column it was read from: in a case
    made here a normalised time is this software's own text, in an imported case it is
    whatever somebody wrote into the database. The heuristics are given all of the values as
    stored. There is no other way to make such a line, and what they find comes with it."""
    line = " | ".join((f"{name}: " if name else "") + header_value(value, limit)
                      for name, value, limit in values)
    return line, scan(" \n ".join(str(value) for _, value, _ in values))


HEADER_CHARS = 160       # of one value


def fence_earlier(number: int, nonce: str, question: str, answer: str) -> str:
    inner = mark_lines(f"Examiner asked: {neutralise(question)}\n"
                       f"Draft answer given (unverified): {neutralise(answer)}")
    return f"<<EARLIER {nonce} {number}>>\n{inner}\n<<END EARLIER {nonce} {number}>>"


def fence(label: str, nonce: str, header: str, body: str) -> str:
    inner = mark_lines(f"{header}\n---\n{neutralise(body)}")
    return f"<<EVIDENCE {nonce} {label}>>\n{inner}\n<<END EVIDENCE {nonce} {label}>>"
