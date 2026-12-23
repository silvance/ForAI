// Rendering helpers for validated answers. Validation itself is done by the server;
// this only splits a sentence into text and citation labels for display.

import type { Segment, SegmentStatus } from "../api/types";

// Mirrors CITE_RE in backend/forai/rag/citations.py.
const CITE_RE = /[[【]\s*(S\d{1,4}(?:\s*(?:[,;]|-|–|to)\s*S\d{1,4})*)\s*[\]】]/gi;
const LABEL_RE = /S(\d{1,4})/gi;

export type AnswerToken =
  | { kind: "text"; text: string }
  | { kind: "cite"; label: string; valid: boolean };

export function normaliseLabel(raw: string): string {
  const m = /S\s*(\d{1,4})/i.exec(raw);
  return m ? `S${parseInt(m[1], 10)}` : raw.toUpperCase();
}

/** Split a segment's text into plain text and citation chips. */
export function tokenizeSegment(segment: Pick<Segment, "text" | "labels" | "invalid_labels">): AnswerToken[] {
  const tokens: AnswerToken[] = [];
  const valid = new Set(segment.labels);
  const text = segment.text;
  let last = 0;
  CITE_RE.lastIndex = 0;
  let group: RegExpExecArray | null;
  while ((group = CITE_RE.exec(text)) !== null) {
    if (group.index > last) tokens.push({ kind: "text", text: text.slice(last, group.index) });
    const inner = group[0];
    let innerLast = 0;
    LABEL_RE.lastIndex = 0;
    let label: RegExpExecArray | null;
    while ((label = LABEL_RE.exec(inner)) !== null) {
      if (label.index > innerLast) tokens.push({ kind: "text", text: inner.slice(innerLast, label.index) });
      const name = `S${parseInt(label[1], 10)}`;
      tokens.push({ kind: "cite", label: name, valid: valid.has(name) });
      innerLast = label.index + label[0].length;
    }
    if (innerLast < inner.length) tokens.push({ kind: "text", text: inner.slice(innerLast) });
    last = group.index + inner.length;
  }
  if (last < text.length) tokens.push({ kind: "text", text: text.slice(last) });
  return tokens;
}

export const SEGMENT_NOTE: Record<SegmentStatus, string> = {
  cited: "",
  uncited: "no source",
  invalid_citation: "invalid reference",
  quote_not_found: "quote not found in cited source",
  structure: "",
};

export const SEGMENT_TITLE: Record<SegmentStatus, string> = {
  cited: "AI-generated statement; every reference points to a record that was supplied to the model.",
  uncited: "Unsupported: the model gave no source reference for this statement.",
  invalid_citation: "Unsupported: the model cited a reference it was never given.",
  quote_not_found: "Unsupported: a quotation in this statement does not appear in the cited record.",
  structure: "",
};

export function isUnsupported(status: SegmentStatus): boolean {
  return status === "uncited" || status === "invalid_citation" || status === "quote_not_found";
}
