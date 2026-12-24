// Every text that reaches the page goes through here: this module stands between the
// compiled JSX and React (`jsxImportSource` in tsconfig.json and vite.config.ts). A
// string that becomes text of the page has the characters of `lib/unseen.ts` written out,
// each in a marked element; so does a tooltip or a label. Done here, and not where each
// value is shown, so that no page can forget it.
//
// React makes text of a string in two ways, whatever stands around it: as a child of
// something that is not a component (an HTML element, a fragment, a context provider,
// Suspense: `shownProps`), and as what a component returns (`shownType`). There is no
// third as long as every element is made by JSX and no component is made by `memo`,
// `forwardRef`, `lazy`, a portal or a class that returns text - which
// backend/tests/test_hardening.py refuses.
//
// Not touched: what the examiner types (`value` of a field) and what a component is
// given before it reaches the page - data stays as stored until it is displayed.
import { createElement, Fragment, type FunctionComponent, type ReactNode } from "react";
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
  if (typeof children === "object" && children !== null && !Array.isArray(children) && Symbol.iterator in children) {
    return content(Array.from(children as Iterable<unknown>), plain, key);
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

type Component = (props: unknown, context?: unknown) => unknown;
const wrapped = new WeakMap<object, Component>();

/** The type to make an element of: for a component, one that shows what it returns. */
export function shownType(type: unknown): unknown {
  if (typeof type !== "function") return type;
  if ((type.prototype as { isReactComponent?: unknown } | undefined)?.isReactComponent) return type;
  let made = wrapped.get(type);
  if (made === undefined) {
    const component = type as Component;
    made = (props, context) => content(component(props, context), false);
    // What React reads of a component, and the name it gives it in a message.
    Object.assign(made, type);
    (made as FunctionComponent).displayName = (type as FunctionComponent).displayName ?? type.name;
    wrapped.set(type, made);
    wrapped.set(made, made);
  }
  return made;
}

export function shownProps<P>(type: unknown, props: P): P {
  // (The children of a component are its data: they are looked at where it puts them.)
  if (typeof type === "function" || props === null || typeof props !== "object") return props;
  const given = props as Record<string, unknown>;
  let out = given;
  const change = (name: string, value: unknown) => {
    if (out === given) out = { ...given };
    out[name] = value;
  };
  if (given.children !== undefined && given.children !== null) {
    const shown = content(given.children, typeof type === "string" && TEXT_ONLY.has(type));
    if (shown !== given.children) change("children", shown);
  }
  if (typeof type !== "string") return out as P;
  for (const name of SPOKEN) {
    const value = given[name];
    if (typeof value === "string" && holdsUnseen(value)) change(name, writtenOut(value));
  }
  return out as P;
}
