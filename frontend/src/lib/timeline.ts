// Period bounds and windows for the timeline. All times are UTC; nothing here uses the
// workstation's own time zone.

import type { TimelineEvent } from "../api/types";

const BOUND = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?Z?)?$/;

/**
 * What the examiner typed -> the bound sent to the server, or null when it is not a date.
 * A date alone is passed on as it is (the server takes the whole day). A time given to the
 * minute or the second includes the whole of that minute or second when it is the end.
 */
export function parsePeriodBound(text: string, end: boolean): string | null {
  const match = BOUND.exec(text.trim());
  if (!match) return null;
  const [, y, mo, d, h, mi, s] = match;
  const year = Number(y);
  const month = Number(mo);
  const day = Number(d);
  if (year < 1 || month < 1 || month > 12 || day < 1) return null;
  const leap = (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1];
  if (day > days) return null;
  if (h === undefined) return `${y}-${mo}-${d}`;
  if (Number(h) > 23 || Number(mi) > 59 || (s !== undefined && Number(s) > 59)) return null;
  if (s === undefined) return `${y}-${mo}-${d}T${h}:${mi}:${end ? "59.999999" : "00"}Z`;
  return `${y}-${mo}-${d}T${h}:${mi}:${s}${end ? ".999999" : ""}Z`;
}

function pad(value: number, width = 2): string {
  return String(value).padStart(width, "0");
}

/** A placed time moved by whole seconds, as "YYYY-MM-DD HH:MM:SS"; null outside years 1-9999. */
export function shiftUtc(utc: string, seconds: number): string | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})/.exec(utc);
  if (!match) return null;
  const date = new Date(0);
  // setUTCFullYear, not Date.UTC: the latter reads years 0-99 as 1900-1999.
  date.setUTCFullYear(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  date.setUTCHours(Number(match[4]), Number(match[5]), Number(match[6]) + seconds, 0);
  const year = date.getUTCFullYear();
  if (!Number.isFinite(date.getTime()) || year < 1 || year > 9999) return null;
  return (
    `${pad(year, 4)}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())} ` +
    `${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(date.getUTCSeconds())}`
  );
}

/** A bucket bound from the server ("…T23:59:59.999999Z") as period text ("… 23:59:59"). */
export function boundToText(utc: string): string {
  return utc.slice(0, 19).replace("T", " ");
}

export const WINDOWS: { label: string; seconds: number }[] = [
  { label: "± 1 min", seconds: 60 },
  { label: "± 5 min", seconds: 300 },
  { label: "± 1 h", seconds: 3600 },
  { label: "± 1 day", seconds: 86400 },
];

export function certaintyLabel(event: Pick<TimelineEvent, "status" | "precision">): string {
  const zone =
    event.status === "explicit_offset" ? "offset in source" : event.status === "assumed_tz" ? "zone assumed" : "zone unknown";
  return event.precision === "date" ? `${zone}, date only` : zone;
}

export function isCertain(event: Pick<TimelineEvent, "status" | "precision">): boolean {
  return event.status === "explicit_offset" && event.precision !== "date";
}
