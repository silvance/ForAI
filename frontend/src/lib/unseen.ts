// Characters a reader cannot see but that change what is read: control characters (but
// not tab and line breaks), every character with the Unicode property Bidi_Control (with
// U+202E a file name stored as "gnp.exe" is displayed as "exe.png"; with U+061C,
// "100-200" as "200-100"), and the tag characters, which can hold a hidden sentence.
// The same set as `forai/reports/render.py` writes out in report files; zero-width
// joiners and spaces, U+2060, U+FEFF and the soft hyphen are left, as there: some scripts
// need them and they reorder nothing. Change both together.
const UNSEEN =
  /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u{e0000}-\u{e007f}]/u;
const UNSEEN_ALL = new RegExp(UNSEEN.source, "gu");

const NAMES: Record<number, string> = {
  0x061c: "Arabic letter mark",
  0x200e: "left-to-right mark",
  0x200f: "right-to-left mark",
  0x202a: "left-to-right embedding",
  0x202b: "right-to-left embedding",
  0x202c: "pop directional formatting",
  0x202d: "left-to-right override",
  0x202e: "right-to-left override",
  0x2066: "left-to-right isolate",
  0x2067: "right-to-left isolate",
  0x2068: "first strong isolate",
  0x2069: "pop directional isolate",
};

export function holdsUnseen(text: string): boolean {
  return UNSEEN.test(text);
}

/** "[U+202E]" for a character. */
export function codeOf(char: string): string {
  return `[U+${(char.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0")}]`;
}

export function nameOf(char: string): string {
  const point = char.codePointAt(0) ?? 0;
  if (NAMES[point]) return NAMES[point];
  if (point >= 0xe0000) return "tag character";
  return "control character";
}

/** The text with every such character written out, as plain text. */
export function writtenOut(text: string): string {
  return holdsUnseen(text) ? text.replace(UNSEEN_ALL, codeOf) : text;
}

export interface Piece {
  text: string;
  /** The character this piece stands for, when it is one that was written out. */
  char?: string;
}

/** The text in pieces: what is shown as it is, and each character that is written out. */
export function pieces(text: string): Piece[] {
  const out: Piece[] = [];
  let from = 0;
  for (const match of text.matchAll(UNSEEN_ALL)) {
    const at = match.index ?? 0;
    if (at > from) out.push({ text: text.slice(from, at) });
    out.push({ text: codeOf(match[0]), char: match[0] });
    from = at + match[0].length;
  }
  if (from < text.length) out.push({ text: text.slice(from) });
  return out;
}

/** What is selected on the page, as the text that is stored: a character the page wrote
 *  out is put back, so that a quotation taken from a record stands in that record. */
export function selectedText(): string {
  const selection = window.getSelection();
  if (!selection || selection.rangeCount === 0) return "";
  const shown = selection.toString();
  const copy = selection.getRangeAt(0).cloneContents();
  const marks = copy.querySelectorAll("[data-char]");
  if (marks.length === 0) return shown;
  marks.forEach((mark) => mark.replaceWith(mark.getAttribute("data-char") ?? ""));
  return copy.textContent ?? "";
}
