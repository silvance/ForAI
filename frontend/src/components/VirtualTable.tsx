// Virtualised, keyboard-navigable table. Only the visible rows are in the DOM, so it
// stays responsive with very large result sets.

import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useRef, type ReactNode } from "react";

import { Icon } from "./Icon";

export interface Column<T> {
  key: string;
  header: string;
  /** A CSS grid track, e.g. "90px" or "minmax(160px, 1fr)". */
  width: string;
  render: (row: T, index: number) => ReactNode;
  sortKey?: string;
  className?: string;
}

export interface SortState {
  key: string;
  direction: "asc" | "desc";
}

export const ROW_MOVE_EVENT = "forai:rowmove";

interface Props<T> {
  rows: T[];
  columns: Column<T>[];
  rowKey: (row: T) => string | number;
  ariaLabel: string;
  rowHeight?: number;
  twoLine?: boolean;
  selectedKey?: string | number | null;
  onSelect?: (row: T, index: number) => void;
  sort?: SortState;
  onSort?: (key: string) => void;
  onEndReached?: () => void;
  /** Respond to the global j/k and arrow shortcuts. */
  keyboard?: boolean;
  empty?: ReactNode;
  footer?: ReactNode;
  /** Narrower than this, the table scrolls sideways instead of squeezing columns. */
  minWidth?: number;
}

const HEAD_HEIGHT = 26;

export function VirtualTable<T>({
  rows,
  columns,
  rowKey,
  ariaLabel,
  rowHeight = 28,
  twoLine = false,
  selectedKey,
  onSelect,
  sort,
  onSort,
  onEndReached,
  keyboard = false,
  empty,
  footer,
  minWidth,
}: Props<T>) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const template = columns.map((c) => c.width).join(" ");
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => rowHeight,
    overscan: 12,
    scrollMargin: HEAD_HEIGHT,
    scrollPaddingStart: HEAD_HEIGHT,
  });
  const items = virtualizer.getVirtualItems();
  const lastIndex = items.length ? items[items.length - 1].index : -1;

  const endRef = useRef(onEndReached);
  endRef.current = onEndReached;
  useEffect(() => {
    if (rows.length > 0 && lastIndex >= rows.length - 8) endRef.current?.();
  }, [lastIndex, rows.length]);

  const stateRef = useRef({ rows, selectedKey, onSelect, rowKey });
  stateRef.current = { rows, selectedKey, onSelect, rowKey };
  useEffect(() => {
    if (!keyboard) return;
    const onMove = (event: Event) => {
      const delta = (event as CustomEvent<{ delta: number }>).detail?.delta ?? 0;
      const state = stateRef.current;
      if (!state.rows.length || !state.onSelect) return;
      const current = state.rows.findIndex((row) => state.rowKey(row) === state.selectedKey);
      const next = Math.max(0, Math.min(state.rows.length - 1, current === -1 ? 0 : current + delta));
      state.onSelect(state.rows[next], next);
      // The selection comes back only after the page has drawn itself again. A key that is
      // held, or pressed again before that, would start from the row before: presses were
      // lost (seen in the browser tests). The next press starts from where this one went.
      state.selectedKey = state.rowKey(state.rows[next]);
      virtualizer.scrollToIndex(next, { align: "auto" });
    };
    window.addEventListener(ROW_MOVE_EVENT, onMove);
    return () => window.removeEventListener(ROW_MOVE_EVENT, onMove);
  }, [keyboard, virtualizer]);

  return (
    <div className="vtable" role="grid" aria-label={ariaLabel} aria-rowcount={rows.length + 1}>
      <div className="vtable-scroll" ref={scrollRef} role="presentation">
        <div className="vtable-inner" style={{ minWidth }} role="presentation">
          <div className="vtable-head" role="row" style={{ gridTemplateColumns: template }}>
            {columns.map((column) => {
              const active = sort && column.sortKey === sort.key;
              return (
                <div
                  key={column.key}
                  role="columnheader"
                  aria-sort={active ? (sort.direction === "asc" ? "ascending" : "descending") : undefined}
                >
                  {column.sortKey && onSort ? (
                    <button onClick={() => onSort(column.sortKey as string)} title={`Sort by ${column.header}`}>
                      {column.header}
                      {active ? <Icon name={sort.direction === "asc" ? "sortAsc" : "sortDesc"} /> : null}
                    </button>
                  ) : (
                    column.header
                  )}
                </div>
              );
            })}
          </div>
          {rows.length === 0 ? (
            <div className="vtable-empty">{empty}</div>
          ) : (
            <div role="rowgroup" style={{ height: virtualizer.getTotalSize(), position: "relative" }}>
              {items.map((item) => {
                const row = rows[item.index];
                const key = rowKey(row);
                return (
                  <div
                    key={key}
                    role="row"
                    aria-rowindex={item.index + 2}
                    aria-selected={selectedKey === key}
                    className={`vtable-row${twoLine ? " two-line" : ""}`}
                    style={{
                      gridTemplateColumns: template,
                      height: item.size,
                      transform: `translateY(${item.start - HEAD_HEIGHT}px)`,
                    }}
                    onClick={() => onSelect?.(row, item.index)}
                  >
                    {columns.map((column) => (
                      <div key={column.key} role="gridcell" className={column.className}>
                        {column.render(row, item.index)}
                      </div>
                    ))}
                  </div>
                );
              })}
            </div>
          )}
          {footer}
        </div>
      </div>
    </div>
  );
}
