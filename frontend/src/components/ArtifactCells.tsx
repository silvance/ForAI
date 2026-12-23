import type { ArtifactSummary } from "../api/types";
import { TS_STATUS_LABEL, formatUtc, tsIsUncertain } from "../lib/format";
import { Icon } from "./Icon";

export function TimeCell({ row }: { row: Pick<ArtifactSummary, "ts_utc" | "ts_original" | "ts_status"> }) {
  if (!row.ts_utc) {
    return (
      <span className="faint" title={`${TS_STATUS_LABEL[row.ts_status] ?? row.ts_status}: ${row.ts_original ?? ""}`}>
        {row.ts_status === "absent" ? "—" : `${row.ts_original ?? ""} (${TS_STATUS_LABEL[row.ts_status] ?? row.ts_status})`}
      </span>
    );
  }
  return (
    <span className="mono" title={`${TS_STATUS_LABEL[row.ts_status] ?? row.ts_status} · original: ${row.ts_original ?? ""}`}>
      {formatUtc(row.ts_utc)}
      {tsIsUncertain(row.ts_status) ? <span aria-label="time zone uncertain"> ~</span> : null}
    </span>
  );
}

export function FlagCell({ row }: { row: Pick<ArtifactSummary, "injection_flags" | "has_warnings" | "duplicate_of"> }) {
  return (
    <span className="row" style={{ gap: 4 }}>
      {row.injection_flags.length > 0 ? (
        <span style={{ color: "var(--unsupported)" }}>
          <Icon name="flag" title="Contains text that looks like instructions aimed at an AI system" />
        </span>
      ) : null}
      {row.has_warnings ? (
        <span style={{ color: "var(--text-2)" }}>
          <Icon name="warn" title="Parse warnings recorded for this record" />
        </span>
      ) : null}
      {row.duplicate_of ? (
        <span style={{ color: "var(--text-3)" }}>
          <Icon name="dup" title={`Same content as ART-${row.duplicate_of}`} />
        </span>
      ) : null}
    </span>
  );
}
