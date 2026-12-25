import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { EntityCoverage, EntityDetail, EntityList, EntityMention, EntityRow, IdentityGroup } from "../api/types";
import { parseHash } from "../lib/router";
import { interpretKey } from "../lib/shortcuts";
import { EntitiesPage } from "../pages/EntitiesPage";
import { AppProvider } from "../state/app";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

interface Call {
  url: string;
  method: string;
  body: Record<string, any>;
}

const HOSTILE = '<img src=x onerror="alert(1)">@attacker.example';

const coverage: EntityCoverage = {
  records_in_scope: 9,
  records_examined: 6,
  records_not_examined: 3,
  extractor_version: "1",
  stale: false,
  capped_records: 0,
  statement: "Identifiers were looked for in 6 of 9 record(s) in scope. 3 record(s) have NOT been examined.",
  model_records: 2,
  model_records_in_part: 0,
  names_statement: "A model was asked for them and answered for 2 of 9 record(s) in scope.",
};

function row(id: number, kind: string, value: string, extra: Partial<EntityRow> = {}): EntityRow {
  return { id, kind, kind_label: kind, value, mentions: 2, records: 1, source: "pattern", inferred: false, groups: [], ...extra };
}

const rows: EntityRow[] = [
  row(1, "phone", "+15550100199"),
  row(2, "phone", "5550100199"),
  row(3, "email", HOSTILE),
  row(4, "person_name", "Mara Voss", { source: "model", inferred: true }),
];

const group: IdentityGroup = {
  id: 1,
  item_uuid: "g-1",
  version: 1,
  status: "active",
  name: "Mara Voss",
  category: "person",
  note: "same handset",
  members: [{ kind: "phone", value: "+15550100199", entity_id: 1, records: 1 }],
  reason: "",
  created_at: "2025-03-20T10:00:00.000000Z",
  created_by_name: "Examiner One",
  content_sha256: "ab".repeat(32),
  records_any_member: 1,
};

function mention(id: number, source: "pattern" | "model", run: number | null): EntityMention {
  return {
    id,
    ref: `ART-${id}`,
    dataset_id: 1,
    evidence_item_id: null,
    source_locator: `row ${id}`,
    artifact_type: "note",
    original_id: String(id),
    original_path: null,
    title: null,
    actor: null,
    recipients: null,
    ts_utc: "2025-03-14T10:00:00.000000Z",
    ts_original: "x",
    ts_status: "explicit_offset",
    ts_tz: "UTC",
    ts_precision: "second",
    duplicate_of: null,
    injection_flags: [],
    has_warnings: false,
    mention: { mention_id: id, raw: "Mara Voss", source, ai_run_id: run, char_start: 4, char_end: 13, before: "<b>by</b> ", after: " at the gate", text: "Mara Voss" },
  };
}

function detail(entity: EntityRow): EntityDetail {
  return {
    entity: { id: entity.id, kind: entity.kind, kind_label: entity.kind_label, value: entity.value, inferred: entity.inferred },
    mentions: 2,
    records: 1,
    first_utc: "2025-03-14T10:00:00.000000Z",
    last_utc: "2025-03-14T10:00:00.000000Z",
    records_without_time: 0,
    datasets: [{ id: 1, name: "notes.csv", records: 1 }],
    spellings: [{ raw: entity.inferred ? "Mara Voss" : "+1 (555) 010-0199", mentions: 2 }],
    found_together: [{ id: 2, kind: "phone", kind_label: "phone", value: "5550100199", shared_records: 1 }],
    found_together_limited: false,
    spellings_total: 2,
    groups: [],
    coverage,
  };
}

let jobs: Record<string, unknown>[] = [];

function install(list: EntityRow[] = rows, groups: IdentityGroup[] = []): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      const body = typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, any>) : {};
      calls.push({ url, method, body });
      const result: EntityList = { items: list, total: list.length, next_offset: null, by_kind: { phone: 2, email: 1, person_name: 1 }, coverage };
      if (url.endsWith("/entities/query")) return json(200, result);
      if (url.endsWith("/entities/status")) {
        return json(200, {
          entities: 4,
          mentions: 8,
          stored_version: "1",
          updated_at: null,
          kinds: [
            { kind: "email", label: "e-mail address", inferred: false },
            { kind: "phone", label: "telephone number", inferred: false },
            { kind: "person_name", label: "name of a person (model-suggested)", inferred: true },
          ],
          coverage,
        });
      }
      if (url.endsWith("/entities/extract") || url.endsWith("/entities/suggest-names")) return json(202, { job_id: 7 });
      if (url.endsWith("/jobs")) return json(200, { jobs });
      if (/\/entities\/\d+\/mentions$/.test(url)) {
        return json(200, { items: [mention(11, url.includes("/4/") ? "model" : "pattern", url.includes("/4/") ? 31 : null)], next_after_id: null });
      }
      const one = /\/entities\/(\d+)$/.exec(url);
      if (one) return json(200, detail(list.find((r) => r.id === Number(one[1])) ?? list[0]));
      if (url.endsWith("/identities") && method === "POST") return json(201, { item: { ...group, name: body.name }, history: [] });
      if (url.includes("/identities/g-1/view")) return json(200, { item: group, history: [group] });
      if (url.includes("/identities")) return json(200, { items: groups });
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
      <EntitiesPage caseUuid="c1" params={params} />
    </AppProvider>,
  );
}

const last = (calls: Call[], suffix: string) => {
  const matching = calls.filter((c) => c.url.endsWith(suffix));
  return matching[matching.length - 1];
};

describe("EntitiesPage", () => {
  const sizes: [string, PropertyDescriptor | undefined][] = [];
  beforeEach(() => {
    localStorage.clear();
    window.location.hash = "#/entities";
    jobs = [];
    // The virtual table reads the size of its scroll area; jsdom has none.
    for (const name of ["clientHeight", "clientWidth"]) {
      sizes.push([name, Object.getOwnPropertyDescriptor(Element.prototype, name)]);
      Object.defineProperty(Element.prototype, name, { configurable: true, get: () => 800 });
    }
  });
  afterEach(() => {
    for (const [name, descriptor] of sizes.splice(0)) {
      if (descriptor) Object.defineProperty(Element.prototype, name, descriptor);
    }
    vi.unstubAllGlobals();
  });

  it("has a shortcut", () => {
    expect(interpretKey("y", true)).toEqual({ type: "navigate", path: "/entities" });
  });

  it("says how many records the list rests on, and what a model was asked", async () => {
    install();
    show();
    expect(await screen.findByTestId("coverage-statement")).toHaveTextContent("3 record(s) have NOT been examined");
    expect(screen.getByTestId("names-statement")).toHaveTextContent("answered for 2 of 9");
    const table = await screen.findByRole("grid", { name: "Identifiers" });
    await within(table).findByText("+15550100199");
    // A pattern find and a model suggestion never look alike.
    expect(within(table).getAllByText("Pattern")).toHaveLength(3);
    expect(within(table).getAllByText("Model-suggested")).toHaveLength(1);
  });

  it("shows text from records as text", async () => {
    install();
    const { container } = show({ e: "4" });
    const table = await screen.findByRole("grid", { name: "Identifiers" });
    expect(await within(table).findByText(HOSTILE)).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
    const mentions = await screen.findByRole("list", { name: "Mentions" });
    await within(mentions).findByText("Mara Voss");
    expect(mentions.textContent).toContain("<b>by</b> ");
    expect(mentions.querySelector("b")).toBeNull();
  });

  it("puts a further part of the mentions in once when the button is pressed twice", async () => {
    install();
    const others = globalThis.fetch;
    const asked: unknown[] = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      if (!/\/entities\/\d+\/mentions$/.test(String(input))) return others(input, init);
      const after = (JSON.parse(String(init?.body)) as { after_id?: number }).after_id;
      asked.push(after);
      if (after === undefined) return json(200, { items: [mention(11, "pattern", null)], next_after_id: 11 });
      await new Promise((resolve) => setTimeout(resolve, 100));          // a slow answer
      return json(200, { items: [mention(12, "pattern", null)], next_after_id: null });
    });
    show({ e: "1" });
    const mentions = await screen.findByRole("list", { name: "Mentions" });
    await userEvent.dblClick(await screen.findByRole("button", { name: "Load more" }));
    await waitFor(() => expect(within(mentions).getAllByRole("listitem")).toHaveLength(2));
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(within(mentions).getAllByRole("listitem")).toHaveLength(2);
    expect(asked).toEqual([undefined, 11]);
  });

  it("marks a model-suggested name as a suggestion and links the run it came from", async () => {
    install();
    show({ e: "4" });
    expect(await screen.findByText(/A model suggested that this text is a name/)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "AI run #31" })).toBeInTheDocument();
    expect(screen.getByText(/does not show that two identifiers belong to the same person/)).toBeInTheDocument();
  });

  it("sends the filters with the query", async () => {
    const calls = install();
    const user = userEvent.setup();
    show();
    await screen.findByTestId("coverage-statement");
    await user.type(screen.getByLabelText("Identifier contains"), "555");
    await user.click(screen.getByRole("checkbox", { name: /telephone number/ }));
    await user.selectOptions(screen.getByLabelText("Found by"), "pattern");
    await waitFor(() => {
      const body = last(calls, "/entities/query").body;
      expect(body.text).toBe("555");
      expect(body.kinds).toEqual(["phone"]);
      expect(body.source).toBe("pattern");
    });
  });

  it("groups only what the examiner chooses, and says what a group is", async () => {
    const calls = install();
    const user = userEvent.setup();
    show();
    const table = await screen.findByRole("grid", { name: "Identifiers" });
    await within(table).findByText("+15550100199");
    expect(screen.queryByRole("button", { name: "New identity group…" })).toBeNull();
    await user.click(screen.getByRole("checkbox", { name: "Choose +15550100199 for a group" }));
    await user.click(screen.getByRole("checkbox", { name: "Choose 5550100199 for a group" }));
    await user.click(screen.getByRole("button", { name: "New identity group…" }));
    const dialog = await screen.findByRole("dialog", { name: "New identity group" });
    expect(within(dialog).getByText(/records your own conclusion/)).toBeInTheDocument();
    const create = within(dialog).getByRole("button", { name: "Create group" });
    expect(create).toBeDisabled(); // no name yet
    await user.type(within(dialog).getByLabelText("Name of the group"), "Mara Voss");
    await user.click(create);
    await waitFor(() => {
      const sent = calls.find((c) => c.url.endsWith("/identities") && c.method === "POST");
      expect(sent?.body).toEqual({
        name: "Mara Voss",
        category: "person",
        note: "",
        members: [
          { kind: "phone", value: "+15550100199" },
          { kind: "phone", value: "5550100199" },
        ],
      });
    });
    await waitFor(() => expect(parseHash(window.location.hash).params).toMatchObject({ tab: "groups", g: "g-1" }));
  });

  it("shows a group with its versions and the caution that it is the examiner's statement", async () => {
    install(rows, [group]);
    show({ tab: "groups", g: "g-1" });
    expect(await screen.findByText("Examiner's grouping")).toBeInTheDocument();
    expect(screen.getByText(/The group is your statement/)).toBeInTheDocument();
    expect(screen.getByText(/v1/, { selector: ".mono" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Revise" })).toBeInTheDocument();
  });

  it("asks the model only after the examiner confirms, with the scope and a record limit", async () => {
    const calls = install();
    const user = userEvent.setup();
    show();
    await screen.findByTestId("coverage-statement");
    await user.click(screen.getByRole("button", { name: "Ask the model for names…" }));
    const dialog = await screen.findByRole("dialog", { name: "Ask the model for names" });
    expect(calls.some((c) => c.url.endsWith("/entities/suggest-names"))).toBe(false);
    expect(within(dialog).getByText(/A model misses names/)).toBeInTheDocument();
    const input = within(dialog).getByLabelText(/Records to give to the model/);
    await user.clear(input);
    await user.type(input, "0");
    expect(within(dialog).getByRole("button", { name: "Start" })).toBeDisabled();
    await user.clear(input);
    await user.type(input, "25");
    await user.click(within(dialog).getByRole("button", { name: "Start" }));
    await waitFor(() => expect(last(calls, "/entities/suggest-names").body.max_records).toBe(25));
    expect(last(calls, "/entities/suggest-names").body.scope).toBeDefined();
  });

  it("shows a running job with its progress and the last run's outcome", async () => {
    jobs = [{ id: 7, kind: "entities", status: "running", progress_current: 40, progress_total: 100, message: "", error: "" }];
    install();
    show();
    expect(await screen.findByRole("status")).toHaveTextContent("Looking for identifiers: 40 of 100 record(s)");
    expect(screen.getByRole("button", { name: "Look for identifiers" })).toBeDisabled();
  });

  it("reports a failed run", async () => {
    jobs = [{ id: 8, kind: "entity_names", status: "failed", progress_current: 0, progress_total: 5, message: "", error: "RuntimeError: the model could not be asked" }];
    install();
    show();
    expect(await screen.findByText(/the model could not be asked/)).toBeInTheDocument();
  });
});
