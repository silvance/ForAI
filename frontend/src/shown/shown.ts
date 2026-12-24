// Every text that reaches the page goes through here: this module stands between the
// compiled JSX and React (`jsxImportSource` in tsconfig.json and vite.config.ts). A
// string given to an HTML element as its content has the characters of `lib/unseen.ts`
// written out, each in a marked element; so does a tooltip or a label. Done here, and
// not where each value is shown, so that no page can forget it.
//
// Not touched: what the examiner types (`value` of a field) and what a component is
// given before it reaches an element - data stays as stored until it is displayed.
import { createElement, Fragment, type ReactNode } from "react";
import { holdsUnseen, nameOf, pieces, writtenOut } from "../lib/unseen";

// Elements whose content can only be text.
const TEXT_ONLY = new Set(["option", "textarea", "title", "text", "tspan", "style", "script"]);
const SPOKEN = ["title", "aria-label", "alt", "placeholder"];

function marked(text: string, key?: string): ReactNode {
  return createElement(
    Fragment,
    key === undefined ? null : { key },
    ...pieces(text).map((piece) =>
      piece.char === undefined
        ? piece.text
        : createElement(
            "span",
            { className: "unseen", "data-char": piece.char, title: `${nameOf(piece.char)}, written out` },
            piece.text,
          ),
    ),
  );
}

function content(children: unknown, plain: boolean, key?: string): unknown {
  if (typeof children === "string") {
    if (!holdsUnseen(children)) return children;
    return plain ? writtenOut(children) : marked(children, key);
  }
  if (Array.isArray(children)) {
    let changed = false;
    const next = children.map((child, index) => {
      const shown = content(child, plain, `unseen-${index}`);
      if (shown !== child) changed = true;
      return shown;
    });
    return changed ? next : children;
  }
  return children;
}

export function shownProps<P>(type: unknown, props: P): P {
  if (typeof type !== "string" || props === null || typeof props !== "object") return props;
  const given = props as Record<string, unknown>;
  let out = given;
  const change = (name: string, value: unknown) => {
    if (out === given) out = { ...given };
    out[name] = value;
  };
  if (given.children !== undefined && given.children !== null) {
    const shown = content(given.children, TEXT_ONLY.has(type));
    if (shown !== given.children) change("children", shown);
  }
  for (const name of SPOKEN) {
    const value = given[name];
    if (typeof value === "string" && holdsUnseen(value)) change(name, writtenOut(value));
  }
  return out as P;
}
