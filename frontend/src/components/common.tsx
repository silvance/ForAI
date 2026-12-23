import { useEffect, useRef, type ReactNode } from "react";

import { ApiError, errorMessage } from "../api/client";
import type { TsStatus } from "../api/types";
import { TS_STATUS_LABEL, percent } from "../lib/format";
import { buildHash } from "../lib/router";
import { splitSnippet } from "../lib/snippet";
import { Icon } from "./Icon";

export function Note({
  kind = "info",
  children,
  role,
}: {
  kind?: "info" | "warn" | "error" | "ok" | "evidence";
  children: ReactNode;
  role?: string;
}) {
  const icon = kind === "ok" ? "check" : kind === "info" || kind === "evidence" ? "info" : "warn";
  return (
    <div className={`note ${kind}`} role={role ?? (kind === "error" ? "alert" : undefined)}>
      <Icon name={icon} />
      <div style={{ minWidth: 0, flex: 1 }}>{children}</div>
    </div>
  );
}

/** Shows an API error; a missing examiner profile gets a direct link to Settings. */
export function ErrorNote({ error }: { error: unknown }) {
  if (!error) return null;
  const needsExaminer = error instanceof ApiError && error.examinerRequired;
  return (
    <Note kind="error">
      {errorMessage(error)}
      {needsExaminer ? (
        <>
          {" "}
          <a href={buildHash("/settings")}>Open Settings</a>
        </>
      ) : null}
    </Note>
  );
}

export function ProgressBar({
  current,
  total,
  label,
}: {
  current: number;
  total: number;
  label?: string;
}) {
  const indeterminate = !total || total <= 0;
  const value = percent(current, total);
  return (
    <div
      className={`progress${indeterminate ? " indeterminate" : ""}`}
      role="progressbar"
      aria-label={label ?? "Progress"}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={indeterminate ? undefined : Math.round(value)}
    >
      <span style={indeterminate ? undefined : { width: `${value}%` }} />
    </div>
  );
}

export function TsBadge({ status }: { status: TsStatus }) {
  const cls = status === "explicit_offset" ? "ok" : status === "absent" ? "" : "warn";
  return (
    <span className={`badge plain ${cls}`} title={`Timestamp status: ${status}`}>
      {status === "explicit_offset" ? null : <Icon name="warn" />}
      {TS_STATUS_LABEL[status] ?? status}
    </span>
  );
}

export function StatusBadge({ status }: { status: string }) {
  const cls =
    status === "complete" || status === "completed" || status === "open"
      ? "ok"
      : status === "failed"
        ? "danger"
        : status === "cancelled" || status === "interrupted" || status === "archived"
          ? "warn"
          : "";
  return <span className={`badge ${cls}`}>{status}</span>;
}

/** Search snippet with matches highlighted. Text only; never interpreted as markup. */
export function Snippet({ text }: { text: string | null | undefined }) {
  const parts = splitSnippet(text);
  return (
    <>
      {parts.map((part, index) =>
        part.match ? <mark key={index}>{part.text}</mark> : <span key={index}>{part.text}</span>,
      )}
    </>
  );
}

export function Modal({
  title,
  onClose,
  children,
  footer,
  wide,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const first = ref.current?.querySelector<HTMLElement>(
      "input:not([disabled]), select:not([disabled]), textarea:not([disabled]), button:not([disabled])",
    );
    (first ?? ref.current)?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onClose();
        return;
      }
      if (event.key !== "Tab" || !ref.current) return;
      // Keep keyboard focus inside the dialog while it is open.
      const focusable = Array.from(
        ref.current.querySelectorAll<HTMLElement>(
          "a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled])",
        ),
      ).filter((el) => el.offsetParent !== null || el === document.activeElement);
      if (focusable.length === 0) return;
      const firstEl = focusable[0];
      const lastEl = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (!ref.current.contains(active)) {
        event.preventDefault();
        firstEl.focus();
      } else if (event.shiftKey && active === firstEl) {
        event.preventDefault();
        lastEl.focus();
      } else if (!event.shiftKey && active === lastEl) {
        event.preventDefault();
        firstEl.focus();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      previous?.focus?.();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <div
      className="overlay"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className={`modal${wide ? " wide" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        ref={ref}
        tabIndex={-1}
      >
        <header>
          <h1>{title}</h1>
          <span className="spacer" />
          <button className="btn ghost small" onClick={onClose} aria-label="Close dialog">
            <Icon name="x" />
          </button>
        </header>
        <div className="body">{children}</div>
        {footer ? <footer>{footer}</footer> : null}
      </div>
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <strong>{title}</strong>
      {children ? <div>{children}</div> : null}
    </div>
  );
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  return (
    <button
      className="btn small ghost"
      title={label}
      aria-label={label}
      onClick={() => {
        void navigator.clipboard?.writeText(text).catch(() => undefined);
      }}
    >
      <Icon name="copy" />
    </button>
  );
}
