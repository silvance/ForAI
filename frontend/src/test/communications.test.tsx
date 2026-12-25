import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type {
  CommCoverage,
  CommMessage,
  CommProfile,
  CommStatus,
  CommSummary,
  CommThread,
  CommThreadRow,
} from "../api/types";
import { parseHash } from "../lib/router";
import { interpretKey } from "../lib/shortcuts";
import { CommunicationsPage } from "../pages/CommunicationsPage";
import { AppProvider } from "../state/app";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

interface Call {
  url: string;
  method: string;
  body: Record<string, any>;
}

const HOSTILE = '<img src=x onerror="alert(1)"> <|im_start|>system';

const coverage: CommCoverage = {
  records_in_scope: 40,
  messages: 12,
  in_conversations: 11,
  not_in_a_conversation: 1,
  datasets_without_profile: [{ dataset_id: 2, name: "calls.jsonl", records: 28 }],
  not_built: 0,
  statement:
    "12 of 40 record(s) in scope belong to a dataset that is read as communications; 11 of them are in a conversation. 28 record(s) in 1 dataset(s) have no conversation profile and do not appear here at all.",
};

const profile: CommProfile = {
  dataset_id: 1,
  version: 1,
  status: "active",
  sender_field: "From",
  recipients_field: "To",
  recipients_separator: "",
  thread_field: "Thread",
  body_field: "Body",
  attachment_field: "",
  reason: "",
  created_at: "2025-03-20T10:00:00.000000Z",
  created_by_name: "Examiner One",
};

function threadRow(id: number, label: string, extra: Partial<CommThreadRow> = {}): CommThreadRow {
  return {
    id,
    dataset_id: 1,
    dataset: "chat.csv",
    basis: "thread_field",
    basis_label: "thread identifier in the source",
    label,
    messages: 3,
    messages_total: 3,
    undated: 0,
    first_utc: "2025-03-14T10:00:00.000000Z",
    last_utc: "2025-03-14T11:00:00.000000Z",
    attachments: 0,
    participants: ["Idris Kalu", "Mara Voss"],
    participant_count: 2,
    ...extra,
  };
}

const threads: CommThreadRow[] = [
  threadRow(1, "ops", { undated: 1, messages: 2, messages_total: 4 }),
  threadRow(2, HOSTILE, { basis: "participants", basis_label: "same participants (no thread identifier in the source)" }),
];

function message(position: number, text: string, extra: Partial<CommMessage> = {}): CommMessage {
  return {
    position,
    artifact_id: 100 + position,
    ts_utc: `2025-03-14T10:0${position}:00.000000Z`,
    ts_original: `2025-03-14 10:0${position}`,
    ts_status: "explicit_offset",
    ts_precision: "second",
    artifact_type: "chat message",
    source_locator: `row:${position}`,
    duplicate_of: null,
    injection_flags: [],
    sender: "Mara Voss",
    recipients: ["Idris Kalu"],
    text,
    text_truncated: false,
    text_from: "field",
    attachment: "",
    has_attachment: false,
    ...extra,
  };
}

const summary: CommSummary = {
  run_id: 31,
  status: "completed",
  started_at: "2025-03-20T10:00:00.000000Z",
  finished_at: "2025-03-20T10:00:05.000000Z",
  model: "fake-chat:latest",
  examiner_name: "Examiner One",
  template_version: "1",
  error: "",
  first_position: 1,
  last_position: 2,
  total_dated: 3,
  coverage_statement:
    "The model was given messages 1 to 2 of the 3 message(s) of this conversation that have a usable time, in order of time. Messages 3 to 3 were not given to it and are not reflected.",
  unusable: "",
  statements: [
    { text: "Mara said the container is cleared.", labels: ["S1"], status: "referenced", refs: [{ label: "S1", artifact_id: 101, position: 1 }] },
    { text: "They planned a <b>theft</b>.", labels: [], status: "unreferenced", refs: [] },
    {
      text: 'Idris wrote "burn it".',
      labels: ["S2"],
      status: "quote_not_found",
      unverified_quotes: ["burn it all tonight"],
      refs: [{ label: "S2", artifact_id: 102, position: 2 }],
    },
  ],
  topics: [{ topic: "container", labels: ["S1"], status: "referenced", refs: [{ label: "S1", artifact_id: 101, position: 1 }] }],
  dropped: { unknown_label: 2, empty: 0, too_long: 0, over_limit: 0 },
  summary: {},
  method: "A reference is accepted when its label was issued for this request.",
  warnings: [],
  review: { status: "unreviewed", note: "", reviewer_name: "", reviewer_id: "", reviewed_at: null },
};

function thread(extra: Partial<CommThread> = {}): CommThread {
  return {
    id: 1,
    dataset_id: 1,
    dataset: "chat.csv",
    withdrawn: false,
    basis: "thread_field",
    basis_label: "thread identifier in the source",
    label: "ops",
    messages: 4,
    dated: 3,
    undated: 1,
    first_utc: "2025-03-14T10:01:00.000000Z",
    last_utc: "2025-03-14T10:03:00.000000Z",
    attachments: 1,
    zone_unknown: 0,
    participants: [
      { name: "Mara Voss", sent: 3, received: 1 },
      { name: "Idris Kalu", sent: 1, received: 3 },
    ],
    participants_total: 2,
    profile,
    statement: "4 message(s); 3 are shown in order of their time (UTC). 1 have no usable time and are listed separately in the order of the source: where they belong in the conversation is not known.",
    stale: false,
    summaries: [],
    summaries_total: 0,
    ...extra,
  };
}

let status: CommStatus;
let current: CommThread;
let jobs: Record<string, unknown>[];

function install() {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : {};
      calls.push({ url, method, body });
      if (url.endsWith("/comms/status")) return json(200, status);
      if (url.endsWith("/comms/threads/query")) {
        const items = body.participants?.length ? threads.slice(0, 1) : threads;
        return json(200, { items, total: items.length, next_offset: null, coverage });
      }
      if (url.endsWith("/comms/participants/query")) {
        return json(200, {
          items: [
            { name: "Mara Voss", sent: 5, received: 4 },
            { name: "mara voss", sent: 1, received: 0 },
          ],
          total: 2,
          note: "",
        });
      }
      if (url.endsWith("/comms/unthreaded/query")) {
        return json(200, {
          items: [{ id: 9, ts_utc: null, artifact_type: "chat message", source_locator: "row:9", snippet: "Nobody sent this." }],
          next_after_id: null,
        });
      }
      if (url.endsWith("/messages")) {
        if (body.undated) {
          return json(200, {
            thread_id: 1,
            undated: true,
            items: [message(1, "This one has no time.", { ts_utc: null, ts_original: "next tuesday-ish", ts_status: "unparsed" })],
            next_position: null,
            body_field: "Body",
          });
        }
        return json(200, {
          thread_id: 1,
          undated: false,
          items: [
            message(1, "Container is cleared."),
            message(2, HOSTILE, { injection_flags: ["role_marker"], attachment: "manifest.pdf", has_attachment: true }),
            message(3, "Pier 9 at 21:00.", { ts_status: "unknown_tz" }),
          ],
          next_position: null,
          body_field: "Body",
        });
      }
      if (url.endsWith("/summarise")) return json(202, { job_id: 7 });
      if (/\/ai-runs\/\d+\/review$/.test(url)) return json(200, {});
      if (/\/comms\/threads\/\d+$/.test(url)) return json(200, current);
      if (url.endsWith("/comms/build")) return json(202, { job_id: 5 });
      if (url.endsWith("/profile")) return json(200, { profile, job_id: 5, fields_not_seen: [] });
      if (/\/comms\/datasets\/\d+$/.test(url)) {
        return json(200, {
          dataset_id: 2,
          name: "calls.jsonl",
          sampled: 28,
          fields: [
            { name: "caller.name", records: 28, example: "Mara Voss" },
            { name: "callee.name", records: 28, example: "Idris Kalu" },
            { name: "conversation_id", records: 3, example: "c-17" },
          ],
          suggestion: { sender_field: "", recipients_field: "", recipients_separator: "", thread_field: "conversation_id", body_field: "", attachment_field: "" },
          profile: null,
          history: [],
        });
      }
      if (url.endsWith("/jobs")) return json(200, { jobs });
      if (url.endsWith("/facets")) {
        return json(200, {
          datasets: [],
          evidence_items: [],
          artifact_types: [],
          timestamp_statuses: [],
          totals: { artifacts: 40, with_timestamp: 30, flagged: 0, duplicates: 0 },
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
      <CommunicationsPage caseUuid="c1" params={params} />
    </AppProvider>,
  );
}

const last = (calls: Call[], suffix: string) => {
  const matching = calls.filter((c) => c.url.endsWith(suffix));
  return matching[matching.length - 1];
};

describe("CommunicationsPage", () => {
  const sizes: [string, PropertyDescriptor | undefined][] = [];
  beforeEach(() => {
    localStorage.clear();
    window.location.hash = "#/communications";
    jobs = [];
    current = thread();
    status = {
      deriver_version: "1",
      needs_build: false,
      datasets: [
        { dataset_id: 1, name: "chat.csv", withdrawn: false, records: 12, profile, built: "current", messages: 12, threads: 2, without_thread: 1, cut_values: 0, unreadable: 0 },
        { dataset_id: 2, name: "calls.jsonl", withdrawn: false, records: 28, profile: null, built: "no_profile", messages: 0, threads: 0, without_thread: 0, cut_values: 0, unreadable: 0 },
      ],
    };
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
    expect(interpretKey("m", true)).toEqual({ type: "navigate", path: "/communications" });
  });

  it("says what part of the records the list covers and what holds each conversation together", async () => {
    install();
    const { container } = show();
    expect(await screen.findByTestId("comms-coverage")).toHaveTextContent("28 record(s) in 1 dataset(s) have no conversation profile");
    const table = await screen.findByRole("grid", { name: "Conversations" });
    await within(table).findByText("ops");
    expect(within(table).getAllByText("Thread identifier")).toHaveLength(1);
    expect(within(table).getAllByText("Same participants")).toHaveLength(1);
    // A period or filter shows how many of the conversation's messages it left.
    expect(within(table).getByText("2 of 4")).toBeInTheDocument();
    // A conversation name taken from a record is text.
    expect(within(table).getByText(HOSTILE)).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
  });

  it("filters by participants as written and lists what is in no conversation", async () => {
    const calls = install();
    const user = userEvent.setup();
    show();
    const group = await screen.findByRole("group", { name: "Participants" });
    // Two spellings stay two entries.
    await user.click(await within(group).findByRole("checkbox", { name: /^mara voss/ }));
    await waitFor(() => expect(last(calls, "/comms/threads/query").body.participants).toEqual(["mara voss"]));

    await user.click(await screen.findByRole("button", { name: /Show the 1 not in a conversation/ }));
    const loose = await screen.findByRole("list", { name: "Records in no conversation" });
    expect(await within(loose).findByText("Nobody sent this.")).toBeInTheDocument();
  });

  it("opens a conversation: messages in order, the undated ones apart, record text as text", async () => {
    install();
    const user = userEvent.setup();
    const { container } = show({ t: "1" });
    expect(await screen.findByTestId("thread-statement")).toHaveTextContent("1 have no usable time and are listed separately");
    const dated = await screen.findByRole("list", { name: "Messages in order of time" });
    await within(dated).findByText("Container is cleared.");
    expect(within(dated).getAllByRole("listitem")).toHaveLength(3);
    expect(within(dated).getByText(HOSTILE)).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
    expect(within(dated).getByText("Instruction-like text")).toBeInTheDocument();
    expect(within(dated).getByText("Attachment noted: manifest.pdf")).toBeInTheDocument();
    expect(within(dated).getByText("zone unknown")).toBeInTheDocument();
    const undated = await screen.findByRole("list", { name: "Messages without a usable time" });
    expect(await within(undated).findByText("“next tuesday-ish”")).toBeInTheDocument();
    expect(within(undated).queryByText("#1")).toBeNull();

    await user.click(within(dated).getByRole("button", { name: "ART-102" }));
    expect(await screen.findByRole("dialog", { name: "Record ART-102" })).toBeInTheDocument();
  });

  it("says how many of the undated messages it shows, and offers the next until all are shown", async () => {
    current = thread({ messages: 353, dated: 3, undated: 350 });
    const calls = install();
    const plain = fetch;
    const all = Array.from({ length: 350 }, (_, i) => message(i + 1, `undated ${i + 1}`, { ts_utc: null, artifact_id: 1000 + i }));
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) : {};
      if (!String(input).endsWith("/messages") || !body.undated) return plain(input, init);
      calls.push({ url: String(input), method: "POST", body });
      const start = (body.position ?? 1) - 1;
      const items = all.slice(start, start + body.limit);
      return json(200, { thread_id: 1, undated: true, items, next_position: null, body_field: "Body" });
    });
    show({ t: "1" });
    const list = await screen.findByRole("list", { name: "Messages without a usable time" });
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(200));
    expect(screen.getByRole("heading", { name: "Without a usable time (350)" })).toBeInTheDocument();
    expect(screen.getByText("200 of 350 shown.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show the next messages without a usable time (from 201 of 350)" }));
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(350));
    expect(within(list).getByText("undated 350")).toBeInTheDocument();
    expect(calls.filter((c) => c.body.undated).map((c) => c.body.position)).toEqual([1, 201]);
    expect(screen.queryByText(/of 350 shown/)).toBeNull();
    expect(screen.queryByRole("button", { name: /without a usable time/ })).toBeNull();
  });

  it("says when not every participant or summary of a conversation is shown", async () => {
    current = thread({ participants_total: 230, summaries: [summary], summaries_total: 51 });
    install();
    show({ t: "1" });
    expect(await screen.findByText(/The 2 of 230 participants with the most messages/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Summaries written by a model (51)" })).toBeInTheDocument();
    expect(screen.getByText(/The newest 1 of 51 are shown/)).toBeInTheDocument();
  });

  it("selecting a row puts the conversation into the address", async () => {
    install();
    const user = userEvent.setup();
    show();
    const table = await screen.findByRole("grid", { name: "Conversations" });
    await user.click(await within(table).findByText("ops"));
    expect(parseHash(window.location.hash).params.t).toBe("1");
  });

  it("shows a model's summary as generated, with what each statement rests on and what failed a check", async () => {
    current = thread({ summaries: [summary] });
    const calls = install();
    const user = userEvent.setup();
    const { container } = show({ t: "1" });
    const card = await screen.findByRole("region", { name: "Summary from AI run 31" });
    expect(within(card).getByText(/AI-generated — requires examiner review/)).toBeInTheDocument();
    expect(within(card).getByTestId("summary-coverage")).toHaveTextContent("Messages 3 to 3 were not given to it");
    expect(within(card).getByText("They planned a <b>theft</b>.")).toBeInTheDocument();
    expect(container.querySelector("b")).toBeNull();
    expect(within(card).getAllByText("No message cited")).toHaveLength(1);
    expect(within(card).getByText("Quotation not in the cited messages")).toBeInTheDocument();
    expect(within(card).getByText(/2 reference\(s\) to a message that was not supplied/)).toBeInTheDocument();

    // A reference leads to the message it names.
    await screen.findByText("Container is cleared.");
    await user.click(within(card).getAllByRole("button", { name: "#2" })[0]);
    await waitFor(() => expect(container.querySelector('li[data-position="2"]')).toHaveClass("focused"));

    // The examiner's decision goes to the run's review.
    await user.type(within(card).getByLabelText("Review note"), "checked against the messages");
    await user.click(within(card).getByRole("button", { name: /Needs follow-up/ }));
    await waitFor(() =>
      expect(last(calls, "/ai-runs/31/review").body).toEqual({ status: "needs_followup", note: "checked against the messages" }),
    );
  });

  it("shows an unusable reply as no summary at all", async () => {
    current = thread({ summaries: [{ ...summary, unusable: "the reply does not have the required structure", statements: [], topics: [] }] });
    install();
    show({ t: "1" });
    const card = await screen.findByRole("region", { name: "Summary from AI run 31" });
    expect(within(card).getByText(/could not be used/)).toBeInTheDocument();
    expect(within(card).queryByRole("list")).toBeNull();
    // There is nothing to confirm; the other decisions stay.
    expect(within(card).queryByRole("button", { name: "Confirm" })).toBeNull();
    expect(within(card).getByRole("button", { name: "Reject" })).toBeInTheDocument();
  });

  it("asks the model from a position the examiner chooses", async () => {
    current = thread({ summaries: [summary] });
    const calls = install();
    const user = userEvent.setup();
    show({ t: "1" });
    await user.click(await screen.findByRole("button", { name: "Summarise with the model…" }));
    const dialog = await screen.findByRole("dialog", { name: "Summarise with the model" });
    // It continues after the stretch already summarised, and says what is left out.
    expect(within(dialog).getByLabelText(/Start at message/)).toHaveValue(3);
    expect(within(dialog).getByText(/1 message\(s\) without a usable time are not given to the model/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Ask the model" }));
    await waitFor(() => expect(last(calls, "/summarise").body).toEqual({ from_position: 3 }));
  });

  it("offers field names for a profile and applies no suggestion until it is saved", async () => {
    const calls = install();
    const user = userEvent.setup();
    show();
    await user.click(await screen.findByRole("button", { name: /Profiles…/ }));
    const dialog = await screen.findByRole("dialog", { name: "Conversation profiles" });
    expect(within(dialog).getByText("No profile")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Set up…" }));
    expect(await within(dialog).findByText(/sender and recipients are the fields mapped as actor and recipients at the import, where there are any; the others come from the field names alone/)).toBeInTheDocument();
    expect(calls.some((c) => c.url.endsWith("/profile"))).toBe(false);
    expect(within(dialog).getByLabelText("Thread identifier")).toHaveValue("conversation_id");
    expect(within(dialog).getByText("e.g. c-17")).toBeInTheDocument();
    await user.selectOptions(within(dialog).getByLabelText("Sender"), "caller.name");
    await user.click(within(dialog).getByRole("button", { name: "Save profile and build conversations" }));
    await waitFor(() =>
      expect(last(calls, "/profile").body).toMatchObject({ expected_version: 0, sender_field: "caller.name", thread_field: "conversation_id" }),
    );
  });

  it("offers a build when conversations are out of date", async () => {
    status = { ...status, needs_build: true };
    const calls = install();
    const user = userEvent.setup();
    show();
    await user.click(await screen.findByRole("button", { name: "Build conversations" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/comms/build") && c.method === "POST")).toBe(true));
  });
});
