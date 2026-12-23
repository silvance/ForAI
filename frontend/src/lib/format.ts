import type { TsStatus } from "../api/types";

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return "—";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${unit === 0 ? value : value.toFixed(value >= 100 ? 0 : 1)} ${units[unit]}`;
}

export function formatCount(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  return n.toLocaleString("en-US");
}

/** "2025-03-14T12:00:00.000000Z" -> "2025-03-14 12:00:00Z" (fraction kept when non-zero). */
export function formatUtc(ts: string | null | undefined): string {
  if (!ts) return "";
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.(\d+))?Z$/.exec(ts);
  if (!match) return ts;
  const fraction = match[3] && /[1-9]/.test(match[3]) ? "." + match[3].replace(/0+$/, "") : "";
  return `${match[1]} ${match[2]}${fraction}Z`;
}

/** Whole-second form for administrative times (created, updated, logged). */
export function formatUtcSeconds(ts: string | null | undefined): string {
  if (!ts) return "";
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.\d+)?Z$/.exec(ts);
  return match ? `${match[1]} ${match[2]}Z` : ts;
}

export function shortHash(hash: string | null | undefined, length = 12): string {
  if (!hash) return "—";
  return hash.length > length ? hash.slice(0, length) + "…" : hash;
}

export function percent(current: number, total: number): number {
  if (!total || total <= 0) return 0;
  return Math.max(0, Math.min(100, (current / total) * 100));
}

export const TS_STATUS_LABEL: Record<TsStatus, string> = {
  explicit_offset: "UTC from source offset",
  assumed_tz: "zone assumed",
  unknown_tz: "zone unknown",
  ambiguous: "ambiguous",
  unparsed: "unparsed",
  absent: "no timestamp",
};

/** Plain-language statement of how certain a normalised timestamp is. */
export function describeTsStatus(status: TsStatus, tz: string | null | undefined): string {
  switch (status) {
    case "explicit_offset":
      return `converted from the offset stated in the source (${tz || "UTC"})`;
    case "assumed_tz":
      return `zone assumed by examiner: ${tz || "?"}`;
    case "unknown_tz":
      return "no time zone in source — ordered as if UTC";
    case "ambiguous":
      return "not normalised — the value is ambiguous";
    case "unparsed":
      return "not normalised — the value could not be read as a date";
    default:
      return "no timestamp recorded";
  }
}

export function tsIsUncertain(status: TsStatus): boolean {
  return status !== "explicit_offset";
}
