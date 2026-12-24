import type { JSX as ReactJSX } from "react/jsx-runtime";
import * as runtime from "react/jsx-runtime";
import { shownProps, shownType } from "./shown";

type Make = (type: unknown, props: unknown, key?: unknown) => ReactJSX.Element;
const base = runtime as unknown as { jsx: Make; jsxs: Make; Fragment: unknown };

export const Fragment = base.Fragment;

export function jsx(type: unknown, props: unknown, key?: unknown): ReactJSX.Element {
  return base.jsx(shownType(type), shownProps(type, props), key);
}

export function jsxs(type: unknown, props: unknown, key?: unknown): ReactJSX.Element {
  return base.jsxs(shownType(type), shownProps(type, props), key);
}

// eslint-disable-next-line @typescript-eslint/no-namespace
export namespace JSX {
  export type ElementType = ReactJSX.ElementType;
  export interface Element extends ReactJSX.Element {}
  export interface ElementClass extends ReactJSX.ElementClass {}
  export interface ElementAttributesProperty extends ReactJSX.ElementAttributesProperty {}
  export interface ElementChildrenAttribute extends ReactJSX.ElementChildrenAttribute {}
  export type LibraryManagedAttributes<C, P> = ReactJSX.LibraryManagedAttributes<C, P>;
  export interface IntrinsicAttributes extends ReactJSX.IntrinsicAttributes {}
  export interface IntrinsicClassAttributes<T> extends ReactJSX.IntrinsicClassAttributes<T> {}
  export interface IntrinsicElements extends ReactJSX.IntrinsicElements {}
}
