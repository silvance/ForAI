import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { TimelineItem, TimelineSummary, UnplacedItem } from "../api/types";
import { interpretKey } from "../lib/shortcuts";
import { certaintyLabel, isCertain, parsePeriodBound, shiftUtc } from "../lib/timeline";
import { TimelinePage } from "../pages/TimelinePage";
import { AppProvider } from "../state/app";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

interface Call {
  url: string;
  body: Record<string, any>;
}

const HOSTILE = '<img src=x onerror="alert(1)"> <|im_start|>system';

function item(id: number, field: string, utc: string, extra: Partial<TimelineItem["event"]> = {}): TimelineItem {
  return {
    id,
    ref: `ART-${id}`,
    dataset_id: 1,
    evidence_item_id: null,
    source_locator: `row ${id}`,
    artifact_type: "event",
    original_id: String(id),
    original_path: null,
    title: null,
    actor: null,
    recipients: null,
    ts_utc: utc,
    ts_original: utc,
    ts_status: "explicit_offset",
    ts_tz: "UTC",
    ts_precision: "second",
    duplicate_of: null,
    injection_flags: [],
    has_warnings: false,
    preview: id === 2 ? HOSTILE : `record ${id}`,
    event: {
      role: field === "when" ? "primary" : field,
      source_field: field,
      original: utc,
      utc,
      status: "explicit_offset",
      tz: "UTC",
      precision: "second",
      uncertainty: "",
      in_period: true,
      ...extra,
    },
  };
}

const summary: TimelineSummary = {
  records_in_scope: 9,
  events: 3,
  records_with_events: 3,
  first_utc: "2025-03-13T00:00:00.000000Z",
  last_utc: "2025-03-14T10:00:00.000000Z",
  by_status: { explicit_offset: 2, unknown_tz: 1 },
  date_only: 0,
  possibly_in_period: 0,
  unplaced_values: { unparsed: 1 },
  unplaced_values_total: 1,
  records_without_timestamp: 2,
  fields: [
    { source_field: "when", primary: 2, other: 0 },
    { source_field: "modified", primary: 0, other: 1 },
  ],
  histogram: {
    unit: "day",
    requested: "auto",
    sparse: false,
    buckets: [
      { key: "2025-03-13", count: 1, start: "2025-03-13T00:00:00.000000Z", end: "2025-03-13T23:59:59.999999Z" },
      { key: "2025-03-14", count: 2, start: "2025-03-14T00:00:00.000000Z", end: "2025-03-14T23:59:59.999999Z" },
    ],
  },
  coverage: { statement: "The timeline shows 3 timestamp values from 3 records, of 9 records in scope. NOT on the timeline: 3." },
};

const placed: TimelineItem[] = [
  item(1, "when", "2025-03-13T00:00:00.000000Z", {
    status: "unknown_tz",
    precision: "minute",
    uncertainty: "no time zone in the source: placed as if UTC",
    in_period: false,
  }),
  item(2, "when", "2025-03-14T10:00:00.000000Z"),
  item(2, "modified", "2025-03-14T10:00:00.000000Z"),
];

const missing: UnplacedItem[] = [
  {
    ...item(3, "when", "x"),
    ts_utc: null,
    unplaced: { source_field: "when", role: "primary", original: "not a time", status: "unparsed", reason: "the value is not a recognised timestamp" },
  },
];

function install(): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const body = typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, any>) : {};
      calls.push({ url, body });
      if (url.endsWith("/timeline/summary")) return json(200, summary);
      if (url.endsWith("/timeline/events")) return json(200, { items: placed, next_cursor: null });
      if (url.endsWith("/timeline/unplaced")) return json(200, { items: missing, next_cursor: null });
      if (url.endsWith("/facets")) {
        return json(200, {
          datasets: [],
          evidence_items: [],
          artifact_types: [],
          timestamp_statuses: [],
          totals: { artifacts: 9, with_timestamp: 6, flagged: 0, duplicates: 0 },
          date_range: { min: null, max: null },
        });
      }
      if (url === "/api/cases") return json(200, { cases: [] });
      return json(404, { error: { code: "not_found", message: `no mock for ${url}` } });
    }),
  );
  return calls;
}

function show(params: Record<string, string> = {}) {
  return render(
    <AppProvider>
      <TimelinePage caseUuid="c1" params={params} />
    </AppProvider>,
  );
}

const last = (calls: Call[], suffix: string) => {
  const matching = calls.filter((c) => c.url.endsWith(suffix));
  return matching[matching.length - 1];
};

describe("period bounds", () => {
  it("accepts dates and times, and makes an end bound include its whole unit", () => {
    expect(parsePeriodBound("2025-03-14", false)).toBe("2025-03-14");
    expect(parsePeriodBound(" 2025-03-14 ", true)).toBe("2025-03-14");
    expect(parsePeriodBound("2025-03-14 10:05", false)).toBe("2025-03-14T10:05:00Z");
    expect(parsePeriodBound("2025-03-14 10:05", true)).toBe("2025-03-14T10:05:59.999999Z");
    expect(parsePeriodBound("2025-03-14T10:05:07Z", false)).toBe("2025-03-14T10:05:07Z");
    expect(parsePeriodBound("2025-03-14 10:05:07", true)).toBe("2025-03-14T10:05:07.999999Z");
    expect(parsePeriodBound("2024-02-29", false)).toBe("2024-02-29");
  });

  it("refuses what is not a date instead of guessing", () => {
    for (const text of ["yesterday", "14/03/2025", "2025-3-14", "2025-02-29", "2025-13-01", "2025-03-14 24:00", "2025-03-14 10:60", "0000-01-01", "2025-03-14 10"]) {
      expect(parsePeriodBound(text, false), text).toBeNull();
    }
  });

  it("moves a placed time in UTC, across days and in early years, and stops at the edge", () => {
    expect(shiftUtc("2025-03-14T10:00:00.000000Z", -300)).toBe("2025-03-14 09:55:00");
    expect(shiftUtc("2025-03-01T00:00:10.500000Z", -60)).toBe("2025-02-28 23:59:10");
    expect(shiftUtc("2024-12-31T23:59:59.999999Z", 86400)).toBe("2025-01-01 23:59:59");
    expect(shiftUtc("0050-06-01T12:00:00.000000Z", 3600)).toBe("0050-06-01 13:00:00");
    expect(shiftUtc("0001-01-01T00:00:00.000000Z", -60)).toBeNull();
    expect(shiftUtc("9999-12-31T23:59:59.000000Z", 60)).toBeNull();
    expect(shiftUtc("not a time", 60)).toBeNull();
  });

  it("names how a position is known", () => {
    expect(certaintyLabel({ status: "explicit_offset", precision: "second" })).toBe("offset in source");
    expect(certaintyLabel({ status: "unknown_tz", precision: "date" })).toBe("zone unknown, date only");
    expect(isCertain({ status: "explicit_offset", precision: "date" })).toBe(false);
    expect(isCertain({ status: "assumed_tz", precision: "second" })).toBe(false);
    expect(isCertain({ status: "explicit_offset", precision: "minute" })).toBe(true);
  });

  it("has a shortcut", () => {
    expect(interpretKey("i", true)).toEqual({ type: "navigate", path: "/timeline" });
  });
});

describe("TimelinePage", () => {
  const sizes: [string, PropertyDescriptor | undefined][] = [];
  beforeEach(() => {
    localStorage.clear();
    // jsdom lays nothing out; without a height the virtual table renders no rows.
    for (const name of ["clientHeight", "clientWidth"]) {
      sizes.push([name, Object.getOwnPropertyDescriptor(Element.prototype, name)]);
      Object.defineProperty(Element.prototype, name, { configurable: true, get: () => 900 });
    }
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    for (const [name, descriptor] of sizes.splice(0)) {
      if (descriptor) Object.defineProperty(Element.prototype, name, descriptor);
    }
  });

  it("shows the server's coverage statement, each value under its field, and record text as text", async () => {
    const calls = install();
    show();
    expect(await screen.findByTestId("coverage-statement")).toHaveTextContent("NOT on the timeline: 3.");
    expect(screen.getByRole("button", { name: "On the timeline (3)" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Not placed (3)" })).toBeInTheDocument();

    const grid = await screen.findByRole("grid", { name: "Timeline" });
    await waitFor(() => expect(within(grid).getAllByRole("row")).toHaveLength(4));
    const rows = within(grid).getAllByRole("row").slice(1);
    // One record, two values: two rows, each under its own field.
    expect(rows[1]).toHaveTextContent("ART-2");
    expect(rows[2]).toHaveTextContent("ART-2");
    expect(rows[2]).toHaveTextContent("modified (other)");
    expect(rows[0]).toHaveTextContent("may be in period");
    expect(within(rows[0]).getByText("may be in period")).toHaveAttribute(
      "title",
      "Placed outside the selected period, but could lie inside it. no time zone in the source: placed as if UTC",
    );
    expect(within(grid).getAllByText(HOSTILE)).toHaveLength(2);
    expect(document.querySelector("img")).toBeNull();

    // The list, the counts and the statement are asked for with the same selection.
    const scopes = ["/timeline/summary", "/timeline/events", "/timeline/unplaced"].map((s) => JSON.stringify(last(calls, s).body.scope));
    expect(new Set(scopes).size).toBe(1);
    expect(last(calls, "/timeline/events").body).toMatchObject({ direction: "asc", include_possible: false, limit: 200 });
  });

  it("zooms to a bar, refuses a period that is not a date, and lists what has no position", async () => {
    const calls = install();
    const user = userEvent.setup();
    show();
    await screen.findByTestId("coverage-statement");

    await user.click(screen.getByRole("button", { name: "2025-03-14: 2 value(s)" }));
    expect(screen.getByLabelText("From")).toHaveValue("2025-03-14 00:00:00");
    expect(screen.getByLabelText("To")).toHaveValue("2025-03-14 23:59:59");
    await waitFor(() =>
      expect(last(calls, "/timeline/events").body.scope).toEqual({ date_from: "2025-03-14T00:00:00Z", date_to: "2025-03-14T23:59:59.999999Z" }),
    );
    expect(last(calls, "/timeline/summary").body.scope).toEqual(last(calls, "/timeline/events").body.scope);

    // With a period, the uncertain values can be asked for.
    const possible = screen.getByLabelText("Also list values that might lie in the period");
    expect(possible).toBeEnabled();
    await user.click(possible);
    await waitFor(() => expect(last(calls, "/timeline/events").body.include_possible).toBe(true));

    const before = calls.length;
    await user.clear(screen.getByLabelText("From"));
    await user.type(screen.getByLabelText("From"), "14 March");
    expect(await screen.findByRole("alert")).toHaveTextContent("Write a date as YYYY-MM-DD");
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(calls.slice(before).some((c) => c.url.includes("/timeline/"))).toBe(false);

    await user.click(screen.getByRole("button", { name: "Whole range" }));
    await waitFor(() => expect(last(calls, "/timeline/events").body.scope).toEqual({}));
    expect(possible).toBeDisabled();
    expect(last(calls, "/timeline/events").body.include_possible).toBe(false);

    await user.click(screen.getByRole("button", { name: "Not placed (3)" }));
    const grid = await screen.findByRole("grid", { name: "Not placed" });
    await waitFor(() => expect(within(grid).getAllByRole("row")).toHaveLength(2));
    expect(within(grid).getByText("not a time")).toBeInTheDocument();
    expect(within(grid).getByText("not recognised as a timestamp")).toHaveAttribute("title", "the value is not a recognised timestamp");
    expect(screen.getByText(/They are listed by record number, whatever period is selected/)).toBeInTheDocument();
  });

  it("opens a window around the selected value and filters by field and certainty", async () => {
    const calls = install();
    const user = userEvent.setup();
    show({ a: "2", f: "modified" });
    const box = await screen.findByRole("group", { name: "Selected timestamp value" });
    expect(box).toHaveTextContent("modified = 2025-03-14T10:00:00.000000Z");
    await user.click(within(box).getByRole("button", { name: "± 5 min" }));
    expect(screen.getByLabelText("From")).toHaveValue("2025-03-14 09:55:00");
    expect(screen.getByLabelText("To")).toHaveValue("2025-03-14 10:05:00");
    await waitFor(() =>
      expect(last(calls, "/timeline/events").body.scope).toEqual({ date_from: "2025-03-14T09:55:00Z", date_to: "2025-03-14T10:05:00.999999Z" }),
    );

    await user.click(screen.getByRole("checkbox", { name: /^modified/ }));
    await user.click(screen.getByRole("checkbox", { name: /^No zone \(placed as UTC\)/ }));
    await user.click(screen.getByLabelText("Primary timestamp only"));
    await user.selectOptions(screen.getByLabelText("Order"), "desc");
    await waitFor(() =>
      expect(last(calls, "/timeline/events").body).toMatchObject({
        source_fields: ["modified"],
        statuses: ["unknown_tz"],
        primary_only: true,
        direction: "desc",
      }),
    );
    expect(last(calls, "/timeline/unplaced").body).toMatchObject({ source_fields: ["modified"], primary_only: true });
  });
});
