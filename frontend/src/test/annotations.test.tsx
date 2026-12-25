import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Annotation, RunDetail } from "../api/types";
import { AnnotationEditor, RecordNotes, useRecordAnnotations } from "../components/Annotations";
import { findingDraftFromRun, headline, parseTags } from "../lib/annotations";
import { buildScope, emptyFilters } from "../lib/scope";
import { interpretKey } from "../lib/shortcuts";
import { NotesPage } from "../pages/NotesPage";
import { AppProvider } from "../state/app";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

interface Call {
  method: string;
  url: string;
  body: Record<string, unknown> | null;
}

function installFetch(routes: (call: Call) => Response | undefined): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const call: Call = {
        method: init?.method ?? "GET",
        url: String(input),
        body: typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : null,
      };
      calls.push(call);
      const response = routes(call);
      if (response) return response;
      if (call.url === "/api/status") return json(503, { error: { code: "unavailable", message: "not in this test" } });
      if (call.url === "/api/cases") return json(200, { cases: [] });
      return json(404, { error: { code: "not_found", message: `no mock for ${call.method} ${call.url}` } });
    }),
  );
  return calls;
}

function annotation(partial: Partial<Annotation>): Annotation {
  return {
    id: 1,
    item_uuid: "11111111-1111-4111-8111-111111111111",
    version: 1,
    kind: "finding",
    status: "draft",
    title: "Gate code was shared",
    body: "A message gives the gate code.",
    tags: [],
    links: [{ type: "artifact", id: 6, quote: "", target: { id: 6, artifact_type: "message", title: null, ts_utc: null } }],
    origin: "examiner",
    reason: "",
    created_at: "2026-03-01T10:00:00.000000Z",
    created_by_name: "Examiner One",
    created_by_id: "E1",
    content_sha256: "ab".repeat(32),
    ...partial,
  };
}

const run = {
  id: 9,
  response_text: "The code was sent [S1]. Later it changed [S2, S9]. See [1] and [S3].",
  validation: {
    segments: [
      { start: 0, end: 23, text: "The code was sent [S1]. ", status: "cited", labels: ["S1"], invalid_labels: [], unverified_quotes: [] },
      { start: 24, end: 50, text: "Later it changed [S2, S9]. ", status: "invalid_citation", labels: ["S2"], invalid_labels: ["S9"], unverified_quotes: [] },
      { start: 51, end: 70, text: "See [1] and [S3].", status: "cited", labels: ["s1"], invalid_labels: [], unverified_quotes: [] },
    ],
  },
  sources: [
    { label: "S1", artifact_id: 41 },
    { label: "S2", artifact_id: 17 },
    { label: "S3", artifact_id: 5 },
  ],
} as unknown as RunDetail;

describe("annotation helpers", () => {
  it("drafts a finding that keeps the run and only the records cited with issued labels", () => {
    const draft = findingDraftFromRun(run);
    expect(draft.origin).toBe("ai_assisted");
    expect(draft.links).toEqual([
      { type: "ai_run", id: 9, quote: "" },
      { type: "artifact", id: 41, quote: "" },
      { type: "artifact", id: 17, quote: "" },
    ]);
    // The statement is the examiner's to write; the answer is only offered.
    expect(draft.title).toBe("");
    expect(draft.body).toBe("");
    // Labels the server issued become record references; anything else is left as it was.
    expect(draft.insertable).toBe("The code was sent [ART-41]. Later it changed [ART-17, S9]. See [1] and [ART-5].");
  });

  it("cleans tags and picks a headline", () => {
    expect(parseTags(" gate   code, ,pier,gate code ")).toEqual(["gate code", "pier"]);
    expect(headline(annotation({ title: "  T  " }))).toBe("T");
    expect(headline(annotation({ title: "", body: "\nfirst line\nsecond" }))).toBe("first line");
    expect(headline(annotation({ kind: "bookmark", title: "", body: "" }))).toBe("ART-6");
  });

  it("sends the bookmark filter only when set, and knows the shortcut", () => {
    expect(buildScope(emptyFilters)).toEqual({});
    expect(buildScope({ ...emptyFilters, bookmarkedOnly: true })).toEqual({ bookmarked_only: true });
    expect(interpretKey("n", true)).toEqual({ type: "navigate", path: "/notes" });
  });
});

describe("AnnotationEditor", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.unstubAllGlobals());

  it("creates an AI-assisted draft that cannot lose its run, and shows the server's refusal", async () => {
    let refuse = true;
    const calls = installFetch((call) => {
      if (call.method === "POST" && call.url === "/api/cases/c1/annotations") {
        if (refuse) return json(422, { error: { code: "quote_not_found", message: "the quoted text does not occur in record ART-41" } });
        return json(201, { item: annotation({ origin: "ai_assisted" }), history: [] });
      }
      return undefined;
    });
    const onSaved = vi.fn();
    render(
      <AppProvider>
        <AnnotationEditor caseUuid="c1" draft={findingDraftFromRun(run)} onClose={() => undefined} onSaved={onSaved} />
      </AppProvider>,
    );
    const dialog = screen.getByRole("dialog", { name: "New finding" });
    expect(within(dialog).getByText(/A model's answer is a lead, not evidence/)).toBeInTheDocument();
    // The run link has no remove button; record links do.
    expect(within(dialog).queryByRole("button", { name: "Remove link to AI run 9" })).toBeNull();
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove link to ART-17" }));
    await userEvent.type(within(dialog).getByLabelText("Title"), "Gate code");
    expect(within(dialog).getByLabelText("Statement")).toHaveValue("");
    await userEvent.click(within(dialog).getByRole("button", { name: /Copy the answer text/ }));
    expect((within(dialog).getByLabelText("Statement") as HTMLTextAreaElement).value).toContain("[ART-41]");
    await userEvent.type(within(dialog).getByLabelText("Quoted text from ART-41"), "not in the record");
    await userEvent.type(within(dialog).getByLabelText("Record number to link"), "art-77{Enter}");
    await userEvent.type(within(dialog).getByLabelText(/Tags/), "gate, code");

    await userEvent.click(within(dialog).getByRole("button", { name: "Save draft finding" }));
    expect(await within(dialog).findByText(/does not occur in record ART-41/)).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();

    refuse = false;
    await userEvent.click(within(dialog).getByRole("button", { name: "Save draft finding" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    const sent = calls.filter((c) => c.method === "POST").pop()?.body;
    expect(sent).toMatchObject({
      kind: "finding",
      origin: "ai_assisted",
      title: "Gate code",
      tags: ["gate", "code"],
      links: [
        { type: "ai_run", id: 9, quote: "" },
        { type: "artifact", id: 41, quote: "not in the record" },
        { type: "artifact", id: 77, quote: "" },
      ],
    });
  });

  it("writes a new version against the version it was opened with", async () => {
    const existing = annotation({ version: 3, kind: "note", status: "active", title: "", body: "old text" });
    const calls = installFetch((call) =>
      call.method === "PUT" ? json(200, { item: { ...existing, version: 4 }, history: [] }) : undefined,
    );
    const onSaved = vi.fn();
    render(
      <AppProvider>
        <AnnotationEditor caseUuid="c1" existing={existing} onClose={() => undefined} onSaved={onSaved} />
      </AppProvider>,
    );
    const dialog = screen.getByRole("dialog", { name: "Edit note (new version 4)" });
    expect(within(dialog).queryByLabelText("Title")).toBeNull();
    await userEvent.clear(within(dialog).getByLabelText("Note"));
    await userEvent.type(within(dialog).getByLabelText("Note"), "new text");
    await userEvent.type(within(dialog).getByLabelText(/Reason for the change/), "typo");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save new version" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const put = calls.find((c) => c.method === "PUT");
    expect(put?.url).toBe(`/api/cases/c1/annotations/${existing.item_uuid}`);
    expect(put?.body).toMatchObject({ expected_version: 3, body: "new text", reason: "typo" });
  });
});

describe("the notes of a record", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function Notes() {
    return <RecordNotes caseUuid="c1" artifactId={6} state={useRecordAnnotations("c1", 6)} />;
  }
  const show = () =>
    render(
      <AppProvider>
        <Notes />
      </AppProvider>,
    );
  const select = (text: string) => {
    const range = { cloneContents: () => document.createDocumentFragment() };
    vi.spyOn(window, "getSelection").mockReturnValue({
      rangeCount: 1, toString: () => text, getRangeAt: () => range,
    } as unknown as Selection);
  };

  it("says that a selection is too long to be quoted, and takes one that fits", async () => {
    installFetch((call) => (call.url.endsWith("/annotations/query") ? json(200, { items: [], next_before_id: null }) : undefined));
    show();
    select("x".repeat(4000));
    await userEvent.click(await screen.findByRole("button", { name: "Add note" }));
    let dialog = screen.getByRole("dialog", { name: "New note" });
    expect(within(dialog).getByLabelText("Quoted text from ART-6")).toHaveValue("x".repeat(4000));
    expect(within(dialog).queryByRole("alert")).toBeNull();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    select("x".repeat(4001));
    await userEvent.click(screen.getByRole("button", { name: "Draft finding" }));
    dialog = screen.getByRole("dialog", { name: "New finding" });
    // Where the quotation would stand, which is empty: a part of it would look like all of it.
    const refersTo = within(dialog).getByRole("group", { name: "Linked records and AI runs" });
    expect(within(refersTo).getByRole("alert")).toHaveTextContent("The text you selected was not taken: it is longer than the 4,000 characters a quotation can hold.");
    expect(within(refersTo).getByLabelText("Quoted text from ART-6")).toHaveValue("");
  });

  it("lists every one of them, also those behind the first page of the server", async () => {
    const note = (id: number) => annotation({ id, item_uuid: `n-${id}`, kind: "note", status: "active", title: "", body: `note ${id}` });
    const calls = installFetch((call) => {
      if (!call.url.endsWith("/annotations/query")) return undefined;
      return call.body?.before_id === 2
        ? json(200, { items: [note(1)], next_before_id: null })
        : json(200, { items: [note(3), note(2)], next_before_id: 2 });
    });
    show();
    expect(await screen.findByText("note 1")).toBeInTheDocument();
    expect(screen.getAllByText(/^note \d$/)).toHaveLength(3);
    expect(calls.filter((c) => c.url.endsWith("/annotations/query"))).toHaveLength(2);
  });
});

describe("NotesPage", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.unstubAllGlobals());

  it("lists items, shows a draft as not confirmed, and confirms only on the examiner's action", async () => {
    const hostile = '<img src=x onerror="alert(1)"> **bold**';
    let current = annotation({ origin: "ai_assisted", body: hostile });
    current.links = [
      { type: "ai_run", id: 9, quote: "", target: { id: 9, question: "gate code", model: "m", started_at: "2026-03-01T09:00:00Z", conversation_id: 4 } },
      { type: "artifact", id: 6, quote: "the code is 4471", target: { id: 6, artifact_type: "message", title: null, ts_utc: null } },
    ];
    const calls = installFetch((call) => {
      const base = "/api/cases/c1/annotations";
      if (call.url === `${base}/summary`) {
        return json(200, {
          counts: { bookmark: { active: 2, removed: 0 }, note: { active: 1, removed: 0 }, finding: { draft: 1, confirmed: 0, withdrawn: 0 } },
          tags: [{ tag: "gate", n: 1 }],
        });
      }
      if (call.url === `${base}/query`) return json(200, { items: [current], next_before_id: null });
      if (call.url === `${base}/${current.item_uuid}` && call.method === "GET") return json(200, { item: current, history: [current] });
      if (call.url === `${base}/${current.item_uuid}` && call.method === "PUT") {
        current = { ...current, version: 2, status: "confirmed" };
        return json(200, { item: current, history: [current] });
      }
      return undefined;
    });
    render(
      <AppProvider>
        <NotesPage caseUuid="c1" params={{ item: current.item_uuid }} />
      </AppProvider>,
    );
    const detail = await screen.findByTestId("annotation-detail");
    // Examiner text is text: no element is created from it.
    expect(within(detail).getAllByText(hostile)).toHaveLength(2); // current text and its history entry
    expect(detail.querySelector("img")).toBeNull();
    expect(within(detail).getByText("drafted from AI answer")).toBeInTheDocument();
    expect(within(detail).getByText(/Not confirmed by an examiner/)).toBeInTheDocument();
    expect(within(detail).getByText("the code is 4471")).toHaveClass("ann-quote");
    expect(within(detail).getByRole("link", { name: "Open conversation" })).toHaveAttribute("href", "#/analysis?c=4");
    expect(screen.getByRole("radio", { name: /Findings/ }).closest("label")).toHaveTextContent("1");

    expect(calls.some((c) => c.method === "PUT")).toBe(false);
    await userEvent.click(within(detail).getByRole("button", { name: "Confirm" }));
    const dialog = screen.getByRole("dialog", { name: "Confirm finding" });
    expect(dialog).toHaveTextContent("It refers to 1 stored record.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ expected_version: 1, status: "confirmed", reason: "" });
    const after = await screen.findByTestId("annotation-detail");
    await waitFor(() => expect(within(after).getByText("confirmed by examiner")).toBeInTheDocument());
    // A confirmed finding offers no Edit; it has to go back to draft first.
    expect(within(after).queryByRole("button", { name: "Edit" })).toBeNull();
    expect(within(after).getByRole("button", { name: "Return to draft" })).toBeInTheDocument();
  });

  it("asks for a reason before withdrawing", async () => {
    const current = annotation({ status: "confirmed" });
    installFetch((call) => {
      const base = "/api/cases/c1/annotations";
      if (call.url === `${base}/summary`) return json(200, { counts: { bookmark: {}, note: {}, finding: {} }, tags: [] });
      if (call.url === `${base}/query`) return json(200, { items: [current], next_before_id: null });
      if (call.url === `${base}/${current.item_uuid}`) return json(200, { item: current, history: [current] });
      return undefined;
    });
    render(
      <AppProvider>
        <NotesPage caseUuid="c1" params={{ item: current.item_uuid }} />
      </AppProvider>,
    );
    const detail = await screen.findByTestId("annotation-detail");
    await userEvent.click(within(detail).getByRole("button", { name: "Withdraw" }));
    const dialog = screen.getByRole("dialog", { name: "Withdraw finding" });
    const go = within(dialog).getByRole("button", { name: "Withdraw" });
    expect(go).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText("Reason"), "superseded");
    expect(go).toBeEnabled();
  });
});
