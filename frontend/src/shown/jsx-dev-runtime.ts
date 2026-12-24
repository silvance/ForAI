// The form of the same thing that the development server and the tests compile to.
import * as runtime from "react/jsx-dev-runtime";
import { shownProps, shownType } from "./shown";

export type { JSX } from "./jsx-runtime";

type MakeDev = (type: unknown, props: unknown, key: unknown, isStatic: boolean, source: unknown,
  self: unknown) => unknown;
const base = runtime as unknown as { jsxDEV: MakeDev; Fragment: unknown };

export const Fragment = base.Fragment;

export function jsxDEV(type: unknown, props: unknown, key: unknown, isStatic: boolean, source: unknown,
  self: unknown): unknown {
  return base.jsxDEV(shownType(type), shownProps(type, props), key, isStatic, source, self);
}
