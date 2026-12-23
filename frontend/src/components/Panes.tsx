// Resizable horizontal panes. Exactly one pane is flexible; the others have a stored
// pixel width adjusted by dragging a splitter or with the arrow keys.

import { useCallback, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";

import { readJson, writeJson } from "../lib/storage";

export interface PaneSpec {
  id: string;
  label: string;
  content: ReactNode;
  /** Initial width in px. Omit for the flexible pane. */
  width?: number;
  min?: number;
  max?: number;
}

const STEP = 16;

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

export function Panes({ storageKey, panes }: { storageKey: string; panes: PaneSpec[] }) {
  const key = `forai.panes.${storageKey}`;
  const [widths, setWidths] = useState<Record<string, number>>(() => {
    const stored = readJson<Record<string, number>>(key, {});
    const initial: Record<string, number> = {};
    for (const pane of panes) {
      if (pane.width !== undefined) {
        const value = typeof stored[pane.id] === "number" ? stored[pane.id] : pane.width;
        initial[pane.id] = clamp(value, pane.min ?? 160, pane.max ?? 900);
      }
    }
    return initial;
  });
  const drag = useRef<{ id: string; startX: number; startWidth: number; sign: number } | null>(null);
  const [dragging, setDragging] = useState<string | null>(null);

  const setWidth = useCallback(
    (pane: PaneSpec, value: number) => {
      if (!Number.isFinite(value)) return;
      setWidths((current) => {
        const next = { ...current, [pane.id]: clamp(value, pane.min ?? 160, pane.max ?? 900) };
        writeJson(key, next);
        return next;
      });
    },
    [key],
  );

  const elements: ReactNode[] = [];
  panes.forEach((pane, index) => {
    const fixed = pane.width !== undefined;
    elements.push(
      <section
        key={pane.id}
        className={`pane${fixed ? "" : " flex"}`}
        style={fixed ? { width: widths[pane.id], flex: "none" } : undefined}
        aria-label={pane.label}
      >
        {pane.content}
      </section>,
    );
    if (index === panes.length - 1) return;
    // The splitter resizes the fixed pane next to it: the one on its left if that is
    // fixed, otherwise the one on its right (where dragging right makes it smaller).
    const next = panes[index + 1];
    const target = fixed ? pane : next;
    if (target.width === undefined) return;
    const sign = fixed ? 1 : -1;
    const min = target.min ?? 160;
    const max = target.max ?? 900;
    const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
      drag.current = { id: target.id, startX: event.clientX, startWidth: widths[target.id], sign };
      setDragging(target.id);
      event.currentTarget.setPointerCapture?.(event.pointerId);
      event.preventDefault();
    };
    const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
      const state = drag.current;
      if (!state || state.id !== target.id) return;
      setWidth(target, state.startWidth + state.sign * (event.clientX - state.startX));
    };
    const onPointerUp = (event: PointerEvent<HTMLDivElement>) => {
      drag.current = null;
      setDragging(null);
      event.currentTarget.releasePointerCapture?.(event.pointerId);
    };
    const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
      let delta = 0;
      if (event.key === "ArrowLeft") delta = -STEP;
      else if (event.key === "ArrowRight") delta = STEP;
      else if (event.key === "Home") delta = -10000;
      else if (event.key === "End") delta = 10000;
      else return;
      event.preventDefault();
      setWidth(target, widths[target.id] + sign * delta);
    };
    elements.push(
      <div
        key={`${pane.id}-splitter`}
        className={`splitter${dragging === target.id ? " dragging" : ""}`}
        role="separator"
        aria-orientation="vertical"
        aria-label={`Resize ${target.label} pane`}
        aria-valuenow={Math.round(widths[target.id])}
        aria-valuemin={min}
        aria-valuemax={max}
        tabIndex={0}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onKeyDown={onKeyDown}
        onDoubleClick={() => setWidth(target, target.width ?? 300)}
      />,
    );
  });

  return <div className="panes">{elements}</div>;
}
