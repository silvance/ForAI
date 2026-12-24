// The examiner's decision on one AI run: confirm, mark for follow-up or reject, with a
// note. Shared by every view that shows something a model produced.

import { useState } from "react";

import type { Review, ReviewStatus } from "../api/types";
import { formatUtcSeconds } from "../lib/format";
import { Icon } from "./Icon";

const REVIEW_CHOICES: { status: ReviewStatus; label: string; icon: string }[] = [
  { status: "confirmed", label: "Confirm", icon: "check" },
  { status: "needs_followup", label: "Needs follow-up", icon: "flag" },
  { status: "rejected", label: "Reject", icon: "x" },
];

export function ReviewControls({
  run,
  disabled,
  confirmable = true,
  onReview,
}: {
  run: { id: number; review: Review };
  disabled: boolean;
  /** False for a run whose request failed or whose reply could not be used: there is
   *  nothing to confirm, and the server refuses it. */
  confirmable?: boolean;
  onReview: (status: ReviewStatus, note: string) => Promise<void>;
}) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const review = run.review;
  const submit = async (status: ReviewStatus) => {
    setBusy(true);
    try {
      await onReview(status, note.trim());
      setNote("");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="stack" style={{ gap: 6 }}>
      {review.status !== "unreviewed" ? (
        <div className="muted">
          Review: <strong>{review.status.replace("_", " ")}</strong> by {review.reviewer_name} ({review.reviewer_id}) at{" "}
          {formatUtcSeconds(review.reviewed_at)}
          {review.note ? <> — “{review.note}”</> : null}
        </div>
      ) : null}
      <div className="row wrap" role="group" aria-label={`Examiner review of run ${run.id}`}>
        <label className="sr-only" htmlFor={`review-note-${run.id}`}>
          Review note
        </label>
        <input
          id={`review-note-${run.id}`}
          type="text"
          placeholder="Review note (recorded in the audit log)"
          value={note}
          onChange={(e) => setNote(e.target.value)}
          style={{ flex: 1, minWidth: 180 }}
          disabled={disabled}
        />
        {REVIEW_CHOICES.filter((choice) => confirmable || choice.status !== "confirmed").map((choice) => (
          <button
            key={choice.status}
            className={`btn small${review.status === choice.status ? " active" : ""}`}
            disabled={disabled || busy}
            onClick={() => void submit(choice.status)}
          >
            <Icon name={choice.icon} /> {choice.label}
          </button>
        ))}
      </div>
    </div>
  );
}
