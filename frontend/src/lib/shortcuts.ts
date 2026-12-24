// Global keyboard shortcuts. "g" followed by a letter navigates; "/" focuses the search
// box; "?" opens help; j/k and the arrow keys move the selected table row.

export const FOCUS_SEARCH_EVENT = "forai:focus-search";

// "/" may be pressed on another page: the request is remembered until the Search page
// has mounted and can take the focus.
let searchFocusPending = false;

export function requestSearchFocus(): void {
  searchFocusPending = true;
  window.dispatchEvent(new Event(FOCUS_SEARCH_EVENT));
}

export function consumeSearchFocus(): boolean {
  const pending = searchFocusPending;
  searchFocusPending = false;
  return pending;
}

export const NAV_KEYS: Record<string, string> = {
  d: "/",
  c: "/cases",
  e: "/evidence",
  s: "/search",
  a: "/analysis",
  i: "/timeline",
  y: "/entities",
  m: "/communications",
  r: "/triage",
  x: "/translation",
  u: "/pictures",
  o: "/documents",
  n: "/notes",
  p: "/reports",
  l: "/audit",
  t: "/settings",
};

export const SHORTCUT_HELP: { keys: string[]; text: string }[] = [
  { keys: ["/"], text: "Focus the search box (opens Search if needed)" },
  { keys: ["g", "d"], text: "Go to Dashboard" },
  { keys: ["g", "c"], text: "Go to Cases" },
  { keys: ["g", "e"], text: "Go to Evidence" },
  { keys: ["g", "s"], text: "Go to Search" },
  { keys: ["g", "i"], text: "Go to Timeline" },
  { keys: ["g", "y"], text: "Go to Entities" },
  { keys: ["g", "m"], text: "Go to Communications" },
  { keys: ["g", "r"], text: "Go to Triage" },
  { keys: ["g", "x"], text: "Go to Translation" },
  { keys: ["g", "u"], text: "Go to Pictures" },
  { keys: ["g", "o"], text: "Go to Documents" },
  { keys: ["g", "a"], text: "Go to AI Analysis" },
  { keys: ["g", "n"], text: "Go to Notes & Findings" },
  { keys: ["g", "p"], text: "Go to Reports" },
  { keys: ["g", "l"], text: "Go to Audit Log" },
  { keys: ["g", "t"], text: "Go to Settings" },
  { keys: ["j"], text: "Select next row (also ↓)" },
  { keys: ["k"], text: "Select previous row (also ↑)" },
  { keys: ["Esc"], text: "Close dialogs and overlays" },
  { keys: ["?"], text: "Show this help" },
];

export function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

export type ShortcutAction =
  | { type: "navigate"; path: string }
  | { type: "focus-search" }
  | { type: "help" }
  | { type: "row"; delta: number }
  | { type: "escape" }
  | { type: "pending-g" }
  | null;

/** Pure key interpreter so the behaviour can be tested without a DOM. */
export function interpretKey(key: string, pendingG: boolean): ShortcutAction {
  if (pendingG) {
    const path = NAV_KEYS[key.toLowerCase()];
    return path ? { type: "navigate", path } : null;
  }
  switch (key) {
    case "g":
      return { type: "pending-g" };
    case "/":
      return { type: "focus-search" };
    case "?":
      return { type: "help" };
    case "j":
    case "ArrowDown":
      return { type: "row", delta: 1 };
    case "k":
    case "ArrowUp":
      return { type: "row", delta: -1 };
    case "Escape":
      return { type: "escape" };
    default:
      return null;
  }
}
