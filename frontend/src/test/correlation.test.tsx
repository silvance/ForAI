import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { EntityCoverage, NearInTimeResult, SharedIdentifiers as SharedList } from "../api/types";
import { formatDistance, NearInTime, SharedIdentifiers } from "../components/Correlation";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

interface Call {
  url: string;
  body: Record<string, any>;
}

const HOSTILE = '<img src=x onerror="alert(1)">@example.org';

const coverage: EntityCoverage = {
  records_in_scope: 10,
  records_examined: 10,
  records_not_examined: 0,
  extractor_version: "1",
  stale: false,
  capped_records: 0,
  statement: "Identifiers were looked for in 10 of 10 record(s) in scope, by fixed patterns (version 1).",
  model_records: 0,
  model_records_in_part: 0,
  names_statement: "",
};

const shared: SharedList = {
  items: [
    {
      id: 7,
      kind: "email",
      kind_label: "E-mail address",
      value: HOSTILE,
      source: "pattern",
      inferred: false,
      units: 3,
      records: 4,
      duplicates: 2,
      in_every_unit: true,
      found_in: [
        { id: 1, name: "EV-1", records: 2, first_utc: "2025-03-14T10:00:00.000000Z", last_utc: "2025-03-14T10:00:00.000000Z" },
        { id: 2, name: "EV-2", records: 1, first_utc: null, last_utc: null },
      ],
      groups: [],
    },
    {
      id: 9,
      kind: "person_name",
      kind_label: "Name of a person (suggested)",
      value: "Mara Voss",
      source: "model",
      inferred: true,
      units: 2,
      records: 2,
      duplicates: 0,
      in_every_unit: false,
      found_in: [],
      groups: [{ item_uuid: "g1", name: "Mara", category: "person" }],
    },
  ],
  total: 2,
  next_offset: null,
  across: "evidence_item",
  units: [
    { id: 1, name: "EV-1", records_in_scope: 3 },
    { id: 2, name: "EV-2", records_in_scope: 4 },
    { id: 3, name: "EV-3", records_in_scope: 1 },
  ],
  records_left_out: 2,
  filters: [],
  with_duplicates: 1,
  only_duplicates: 0,
  statement: "Compared across the 3 evidence items that have records in scope: 2 identifier(s) stand in records of at least 2 of them. 2 record(s) in scope belong to no evidence item and are left out of this comparison; compare by dataset to include them.",
  coverage,
};

const near: NearInTimeResult = {
  anchor: { source_field: "when", role: "primary", original: "2025-03-14T10:00:00+00:00", utc: "2025-03-14T10:00:00.000000Z", status: "explicit_offset", tz: "+00:00", precision: "second", uncertainty: "" },
  values: [
    { source_field: "when", role: "primary", original: "2025-03-14T10:00:00+00:00", utc: "2025-03-14T10:00:00.000000Z", status: "explicit_offset", tz: "+00:00", precision: "second", uncertainty: "" },
    { source_field: "modified", role: "extra", original: "2025-03-15 09:00", utc: "2025-03-15T09:00:00.000000Z", status: "unknown_tz", tz: null, precision: "minute", uncertainty: "no time zone in the source" },
    { source_field: "accessed", role: "extra", original: "soon", utc: null, status: "unparsed", tz: null, precision: null, uncertainty: "" },
  ],
  across: "evidence_item",
  window_seconds: 300,
  items: [
    {
      id: 12,
      ref: "ART-12",
      dataset_id: 3,
      evidence_item_id: 3,
      source_locator: "row:1",
      artifact_type: "message",
      original_id: "C1",
      original_path: null,
      title: null,
      actor: null,
      recipients: null,
      ts_utc: "2025-03-14T10:02:00.000000Z",
      ts_original: "2025-03-14T10:02:00+00:00",
      ts_status: "explicit_offset",
      ts_tz: "+00:00",
      ts_precision: "second",
      duplicate_of: null,
      injection_flags: [],
      has_warnings: false,
      preview: '<script>alert(1)</script> shared text',
      event: { source_field: "when", role: "primary", original: "x", utc: "2025-03-14T10:02:05.000000Z", status: "unknown_tz", tz: null, precision: "second", uncertainty: "no time zone in the source: placed as if UTC", seconds_from_anchor: 125 },
      unit: { id: 3, name: "EV-3" },
      copy_of_record: false,
    },
  ],
  total: 1,
  by_unit: [{ id: 3, name: "EV-3", values: 1 }],
  same_unit: 1,
  possible_outside: 2,
  possible_by_anchor: 0,
  uncertain_listed: 1,
  duplicate_records: 0,
  duplicates_of_record: 0,
  statement: 'Within 5 minutes of 2025-03-14T10:00:00.000000Z (the value of "when" of ART-1): 1 timestamp value(s) in records of 1 other evidence item. Values close in time are not thereby connected.',
};

function install(answer: (call: Call) => Response) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const call = { url: String(input), body: init?.body ? JSON.parse(String(init.body)) : {} };
      calls.push(call);
      return answer(call);
    }),
  );
  return calls;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("formatDistance", () => {
  it("says how far and in which direction", () => {
    expect(formatDistance(125)).toBe("+2 min 5 s");
    expect(formatDistance(-3780)).toBe("−1 h 3 min");
    expect(formatDistance(0.2)).toBe("same second");
    expect(formatDistance(86400)).toBe("+24 h");
  });
});

describe("SharedIdentifiers", () => {
  it("shows the server's statement, how common each identifier is, and text as text", async () => {
    const calls = install(() => json(200, shared));
    const opened: number[] = [];
    const totals: number[] = [];
    const { container } = render(
      <SharedIdentifiers caseUuid="c1" scope={{ dataset_ids: [1] } as any} kinds={["email"]} text="exa" source="any" selectedId={9} onOpen={(id) => opened.push(id)} onTotal={(n) => totals.push(n)} />,
    );
    expect(await screen.findByTestId("shared-statement")).toHaveTextContent("2 record(s) in scope belong to no evidence item and are left out");
    expect(calls[0].url).toBe("/api/cases/c1/correlation/identifiers");
    expect(calls[0].body).toMatchObject({ scope: { dataset_ids: [1] }, kinds: ["email"], text: "exa", source: "any", across: "evidence_item", sort: "units", min_units: 2, offset: 0 });
    expect(totals).toEqual([2]);

    expect(container.querySelector("img")).toBeNull();
    const row = screen.getByRole("button", { name: HOSTILE }).closest("tr") as HTMLElement;
    expect(within(row).getByText("3 of 3")).toBeInTheDocument();
    expect(within(row).getByText("all")).toHaveAttribute("title", expect.stringContaining("says little"));
    expect(within(row).getByText("EV-2").closest(".shared-unit")).toHaveAttribute("title", "no record with a placed time");
    expect(within(row).getByText("2 copies")).toHaveAttribute("title", expect.stringContaining("one record imported more than once"));
    const suggested = screen.getByRole("button", { name: "Mara Voss" }).closest("tr") as HTMLElement;
    expect(within(suggested).queryByText(/cop(y|ies)$/)).toBeNull();
    expect(suggested).toHaveClass("selected");
    expect(within(suggested).getByText("Model-suggested")).toHaveClass("badge", "ai");
    expect(within(suggested).getByText("2 of 3")).toBeInTheDocument();
    expect(within(suggested).queryByText("all")).toBeNull();
    expect(within(suggested).getByText("Mara")).toBeInTheDocument();

    await userEvent.setup().click(screen.getByRole("button", { name: "Mara Voss" }));
    expect(opened).toEqual([9]);
  });

  it("asks again when what is compared changes, and says when nothing is shared", async () => {
    const calls = install((call) => json(200, call.body.across === "dataset" ? { ...shared, items: [], total: 0, across: "dataset", records_left_out: 0 } : shared));
    const user = userEvent.setup();
    render(<SharedIdentifiers caseUuid="c1" scope={{} as any} kinds={[]} text="" source="any" selectedId={null} onOpen={() => undefined} />);
    await screen.findByTestId("shared-statement");
    // As many choices as there are items to be in.
    expect(within(screen.getByLabelText("In at least")).getAllByRole("option").map((o) => o.textContent)).toEqual(["2 evidence items", "3 evidence items"]);
    await user.selectOptions(screen.getByLabelText("In at least"), "3");
    await waitFor(() => expect(calls[calls.length - 1].body.min_units).toBe(3));
    await user.selectOptions(screen.getByLabelText("Order"), "rarest");
    await waitFor(() => expect(calls[calls.length - 1].body.sort).toBe("rarest"));
    await user.selectOptions(screen.getByLabelText("Compare across"), "dataset");
    expect(await screen.findByText("No identifier stands in 3 or more of the datasets")).toBeInTheDocument();
    expect(calls[calls.length - 1].body).toMatchObject({ across: "dataset", min_units: 3, sort: "rarest" });
  });

  it("does not say that nothing is shared when filters were set, and shows their text as text", async () => {
    const statement = `Compared across the 3 evidence items that have records in scope, under these filters - holding the text "${HOSTILE}" (letter case ignored): 0 identifier(s) that pass them stand in records of at least 2 of these evidence items.`;
    install(() => json(200, { ...shared, items: [], total: 0, filters: [`holding the text "${HOSTILE}" (letter case ignored)`], statement }));
    const { container } = render(<SharedIdentifiers caseUuid="c1" scope={{} as any} kinds={[]} text={HOSTILE} source="any" selectedId={null} onOpen={() => undefined} />);
    expect((await screen.findByTestId("shared-statement")).textContent).toBe(statement);
    expect(screen.getByText("No identifier that passes the filters stands in 2 or more of the evidence items")).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
  });
});

describe("NearInTime", () => {
  it("asks only when told to, and shows distance, item and uncertainty with the server's statement", async () => {
    const calls = install(() => json(200, near));
    const opened: number[] = [];
    const user = userEvent.setup();
    const { container } = render(<NearInTime caseUuid="c1" artifactId={1} onOpenArtifact={(id) => opened.push(id)} />);
    const region = screen.getByRole("region", { name: "Near in time in other items" });
    expect(within(region).getByText(/Asked for, not shown by default/)).toBeInTheDocument();
    expect(calls).toHaveLength(0);

    await user.click(within(region).getByRole("button", { name: "Look" }));
    expect(await within(region).findByTestId("near-statement")).toHaveTextContent("Values close in time are not thereby connected.");
    expect(calls[0].body).toEqual({ artifact_id: 1, across: "evidence_item", window_seconds: 300, source_field: "" });
    const item = within(region).getByRole("listitem");
    expect(within(item).getByText("+2 min 5 s")).toBeInTheDocument();
    expect(within(item).getByText("EV-3")).toHaveClass("badge");
    expect(within(item).getByText(/no time zone in the source: placed as if UTC/)).toHaveClass("near-uncertain");
    expect(within(item).getByText(/<script>alert\(1\)<\/script> shared text/)).toBeInTheDocument();
    expect(container.querySelector("script")).toBeNull();
    await user.click(within(item).getByRole("button", { name: "ART-12" }));
    expect(opened).toEqual([12]);

    // Only the values that have a place in time can be compared; changing one asks again.
    const fields = within(region).getByLabelText("Which value of this record");
    expect(within(fields).getAllByRole("option").map((o) => o.textContent)).toEqual(["when", "modified"]);
    await user.selectOptions(fields, "modified");
    await waitFor(() => expect(calls[calls.length - 1].body.source_field).toBe("modified"));
    await user.selectOptions(within(region).getByLabelText("Distance"), "3600");
    await waitFor(() => expect(calls[calls.length - 1].body).toMatchObject({ window_seconds: 3600, source_field: "modified" }));
  });

  it("marks a value whose record is a copy of this one or a duplicate of another", async () => {
    const [item] = near.items;
    const items = [
      { ...item, copy_of_record: true },
      { ...item, id: 13, ref: "ART-13", copy_of_record: true, duplicate_of: 1 },
      { ...item, id: 14, ref: "ART-14", duplicate_of: 9 },
      { ...item, id: 15, ref: "ART-15" },
    ];
    install(() => json(200, { ...near, items }));
    render(<NearInTime caseUuid="c1" artifactId={1} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Look" }));
    const listed = await screen.findAllByRole("listitem");
    expect(listed.map((li) => within(li).queryByText(/^(Copy of this record|Duplicate of ART-\d+)$/)?.textContent ?? null)).toEqual(["Copy of this record", "Copy of this record", "Duplicate of ART-9", null]);
  });

  it("says what the server says when nothing can be near, and forgets the answer for another record", async () => {
    install(() => json(200, { ...near, anchor: null, items: [], total: 0, statement: "This record has no timestamp value that could be placed in time; nothing can be said to be near it. No time was made up for it." }));
    const user = userEvent.setup();
    const { rerender } = render(<NearInTime caseUuid="c1" artifactId={1} />);
    await user.click(screen.getByRole("button", { name: "Look" }));
    expect(await screen.findByTestId("near-statement")).toHaveTextContent("No time was made up for it.");
    expect(screen.queryByRole("listitem")).toBeNull();
    rerender(<NearInTime caseUuid="c1" artifactId={2} />);
    await waitFor(() => expect(screen.queryByTestId("near-statement")).toBeNull());
    expect(screen.getByRole("button", { name: "Look" })).toBeInTheDocument();
  });

  it("shows a refusal as the server words it", async () => {
    install(() => json(404, { error: { code: "not_found", message: "no such record in this case" } }));
    render(<NearInTime caseUuid="c1" artifactId={99} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Look" }));
    expect(await screen.findByText(/no such record in this case/)).toBeInTheDocument();
  });
});
