// Helpers for the examiner's bookmarks, notes and findings.

import type { Annotation, AnnotationKind, AnnotationLink, AnnotationStatus, RunDetail } from "../api/types";

export const ANNOTATIONS_CHANGED = "forai:annotations-changed";

/** Tell every open view that shows annotations to load them again. */
export function announceAnnotationsChanged(): void {
  window.dispatchEvent(new Event(ANNOTATIONS_CHANGED));
}

export const KIND_LABEL: Record<AnnotationKind, string> = {
  bookmark: "Bookmark",
  note: "Note",
  finding: "Finding",
};

export const STATUS_LABEL: Record<AnnotationStatus, string> = {
  active: "active",
  removed: "removed",
  draft: "draft — not confirmed",
  confirmed: "confirmed by examiner",
  withdrawn: "withdrawn",
};

export interface Draft {
  kind: "note" | "finding";
  title: string;
  body: string;
  tags: string[];
  links: AnnotationLink[];
  origin: "examiner" | "ai_assisted";
  /** Text the examiner may choose to copy into the statement (a model's answer). */
  insertable?: string;
}

export function parseTags(text: string): string[] {
  const out: string[] = [];
  for (const part of text.split(",")) {
    const tag = part.trim().replace(/\s+/g, " ");
    if (tag && !out.includes(tag)) out.push(tag);
  }
  return out;
}

export function linkRef(link: Pick<AnnotationLink, "type" | "id">): string {
  return link.type === "artifact" ? `ART-${link.id}` : `AI run ${link.id}`;
}

/** One line that stands for an item in a list. */
export function headline(item: Pick<Annotation, "kind" | "title" | "body" | "links">): string {
  if (item.title.trim()) return item.title.trim();
  const firstLine = item.body.trim().split(/\r?\n/)[0] ?? "";
  if (firstLine) return firstLine;
  return item.kind === "bookmark" && item.links[0] ? linkRef(item.links[0]) : "(no text)";
}

/**
 * A draft finding for a model's answer: linked to the run and to the records the answer
 * cited with labels the server issued. The statement is left for the examiner to write;
 * the answer text is offered separately, with its per-request labels replaced by record
 * references, because a label such as S3 means nothing outside that one run.
 */
export function findingDraftFromRun(run: Pick<RunDetail, "id" | "response_text" | "validation" | "sources">): Draft {
  const byLabel = new Map(run.sources.map((source) => [source.label.toUpperCase(), source.artifact_id]));
  const cited: number[] = [];
  for (const segment of run.validation?.segments ?? []) {
    for (const label of segment.labels) {
      const id = byLabel.get(label.toUpperCase());
      if (id !== undefined && !cited.includes(id)) cited.push(id);
    }
  }
  const insertable = run.response_text.replace(/[[［]([^[\]［］]*)[\]］]/g, (whole, inner: string) => {
    let replaced = false;
    const text = inner.replace(/\bS\d+\b/gi, (label) => {
      const id = byLabel.get(label.toUpperCase());
      if (id === undefined) return label;
      replaced = true;
      return `ART-${id}`;
    });
    return replaced ? `[${text}]` : whole;
  });
  return {
    kind: "finding",
    title: "",
    body: "",
    tags: [],
    origin: "ai_assisted",
    links: [
      { type: "ai_run", id: run.id, quote: "" },
      ...cited.map((id): AnnotationLink => ({ type: "artifact", id, quote: "" })),
    ],
    insertable,
  };
}
