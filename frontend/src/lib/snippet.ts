// Search snippets mark matches with control characters: \x02 = start, \x03 = end.

export const MARK_START = "\x02";
export const MARK_END = "\x03";

export interface SnippetPart {
  text: string;
  match: boolean;
}

/** Split a snippet into plain and matched parts. Unbalanced markers are tolerated. */
export function splitSnippet(snippet: string | null | undefined): SnippetPart[] {
  const parts: SnippetPart[] = [];
  if (!snippet) return parts;
  let inMatch = false;
  let current = "";
  const flush = () => {
    if (current) parts.push({ text: current, match: inMatch });
    current = "";
  };
  for (const ch of snippet) {
    if (ch === MARK_START) {
      flush();
      inMatch = true;
    } else if (ch === MARK_END) {
      flush();
      inMatch = false;
    } else {
      current += ch;
    }
  }
  flush();
  return parts;
}

export function stripMarkers(snippet: string | null | undefined): string {
  return (snippet ?? "").split(MARK_START).join("").split(MARK_END).join("");
}
