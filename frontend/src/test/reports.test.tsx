import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ReportMeta, ReportSection } from "../api/types";
import { ReportDocument } from "../components/ReportDocument";
import { parseHash } from "../lib/router";
import { interpretKey } from "../lib/shortcuts";
import { ReportsPage } from "../pages/ReportsPage";
import { AppProvider } from "../state/app";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

interface Call {
  url: string;
  method: string;
  body: Record<string, any>;
}

const HOSTILE = '<img src=x onerror="alert(1)"> Gate code was shared';
const UUID = "11111111-2222-3333-4444-555555555555";

const meta: ReportMeta = {
  id: 1,
  report_uuid: UUID,
  title: HOSTILE,
  content_sha256: "ab".repeat(32),
  created_at: "2025-03-20T10:00:00.000000Z",
  created_by_name: "Examiner One",
  created_by_id: "EX-1",
};

const sections: ReportSection[] = [
  { heading: "1. Case information", blocks: [{ type: "kv", rows: [["Case number", "CASE-001"]] }] },
  {
    heading: "5. Reviewed findings",
    blocks: [
      {
        type: "item",
        label: "Finding (confirmed by the examiner)",
        draft: false,
        ai_assisted: true,
        title: HOSTILE,
        body: "A message gives the gate code.\n<b>second line</b>",
        meta: "version 2 of 2025-03-20 by Examiner One",
        references: [
          [
            ["Record", "ART-3 (chat message)"],
            ["Quoted from the record", "the code is 4471"],
          ],
          [
            ["Model run (AI-GENERATED)", "RUN-7: chat, model fake-chat:latest"],
            ["The model's answer", "not repeated here: the run is not reviewed"],
          ],
        ],
      },
    ],
  },
  {
    heading: "Drafts - not approved",
    blocks: [
      { type: "p", text: "What follows was written but not confirmed by the examiner. It is not a finding." },
      { type: "item", label: "DRAFT - not approved, not a finding", draft: true, ai_assisted: false, title: "Unfinished", body: "Perhaps.", meta: "version 1", references: [] },
    ],
  },
  { heading: "7. Model and software information", blocks: [{ type: "table", header: ["Model", "Runs"], rows: [["fake-chat:latest", "1"]] }] },
];

const outline = { findings: 1, drafts: 1, notes: 0, references: 2, findings_without_a_record: 0, remarks: ["1 confirmed finding(s) were drafted from a model's answer and are marked as AI-assisted."] };

let stored: ReportMeta[];
let archived: boolean;
let total: number | null; // of stored reports, where it is not the number listed
let refused: { status: number; code: string; message: string } | null;

function install() {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : {};
      calls.push({ url, method, body });
      if (url === "/api/cases") {
        return json(200, { cases: [{ case_uuid: "c1", case_number: "CASE-001", name: "Synthetic", status: archived ? "archived" : "open" }] });
      }
      if (url.endsWith("/annotations/query")) {
        return json(200, {
          items: [
            { item_uuid: "f-1", kind: "finding", status: "confirmed", title: "Gate code", origin: "ai_assisted" },
            { item_uuid: "f-2", kind: "finding", status: "draft", title: "Unfinished", origin: "examiner" },
            { item_uuid: "f-3", kind: "finding", status: "withdrawn", title: "Taken back", origin: "examiner" },
          ],
          next_before_id: null,
        });
      }
      if (url.endsWith("/reports/preview")) return json(200, { outline: { ...outline, remarks: [] }, sections });
      if (url.endsWith("/reports") && method === "GET") return json(200, { reports: stored, total: total ?? stored.length });
      if (url.endsWith("/reports") && method === "POST") {
        if (!body.title.trim()) return json(422, { error: { code: "invalid", message: "a report needs a title" } });
        stored = [meta];
        return json(201, { report: meta, outline });
      }
      if (url.endsWith(`/reports/${UUID}`) && refused) return json(refused.status, { error: { code: refused.code, message: refused.message } });
      if (url.endsWith(`/reports/${UUID}`)) return json(200, { report: meta, outline, sections });
      if (url.endsWith(`/reports/${UUID}/files`)) {
        if (body.format === "docx") {
          return json(503, { error: { code: "export_not_written", message: "the file could not be written to the exports folder (disk full); nothing was recorded" } });
        }
        return json(201, {
          file_name: `CASE-001_20250320T100000_abc123.report.${body.format}`,
          format: body.format,
          size_bytes: 2048,
          sha256: "cd".repeat(32),
          report_uuid: UUID,
          download_url: `/api/exports/CASE-001_20250320T100000_abc123.report.${body.format}`,
          directory: "D:\\forai\\exports",
        });
      }
      return json(200, {});
    }),
  );
  return calls;
}

function mount(params: Record<string, string> = {}) {
  return render(
    <AppProvider>
      <ReportsPage caseUuid="c1" params={params} />
    </AppProvider>,
  );
}

beforeEach(() => {
  stored = [];
  archived = false;
  total = null;
  refused = null;
  window.location.hash = "#/reports";
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ReportDocument", () => {
  it("shows every value as text and marks drafts and model output", () => {
    const { container } = render(<ReportDocument sections={sections} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(screen.getByRole("heading", { name: HOSTILE })).toBeInTheDocument();
    expect(screen.getByText(/<b>second line<\/b>/)).toBeInTheDocument();

    const findings = screen.getByRole("region", { name: "5. Reviewed findings" });
    expect(within(findings).getByText("AI-assisted")).toHaveClass("badge", "ai");
    expect(within(findings).getByText("AI-generated")).toHaveClass("badge", "ai");
    expect(within(findings).queryByText("Unfinished")).toBeNull();

    const drafts = screen.getByRole("region", { name: "Drafts - not approved" });
    const draft = within(drafts).getByText("Unfinished").closest(".report-item");
    expect(draft).toHaveClass("draft");
    expect(within(draft as HTMLElement).getByText("DRAFT - not approved, not a finding")).toBeInTheDocument();
    expect(within(draft as HTMLElement).getByText("No supporting reference.")).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "fake-chat:latest" })).toBeInTheDocument();
  });

  it("never calls a model-assisted draft approved", () => {
    const item = { type: "item" as const, label: "", ai_assisted: true, title: "", body: "", meta: "", references: [] };
    render(<ReportDocument sections={[{ heading: "x", blocks: [{ ...item, draft: true }, { ...item, draft: false }] }]} />);
    const [draft, other] = screen.getAllByText("AI-assisted");
    expect(draft).toHaveAttribute("title", "Drafted from a model's answer; not approved by the examiner");
    expect(other).toHaveAttribute("title", "Drafted from a model's answer, then saved by the examiner");
  });
});

describe("ReportsPage", () => {
  it("previews without storing, and what is previewed goes when the request changes", async () => {
    const calls = install();
    const user = userEvent.setup();
    mount();
    expect(await screen.findByText("No report has been stored")).toBeInTheDocument();
    const preview = screen.getByRole("button", { name: "Preview" });
    expect(preview).toBeDisabled();
    expect(screen.getByRole("button", { name: "Store report" })).toBeDisabled();

    await user.type(screen.getByLabelText("Title"), "Examination report");
    expect(await screen.findByText("Every confirmed finding (1)")).toBeInTheDocument();
    await user.click(preview);
    expect(await screen.findByRole("region", { name: "5. Reviewed findings" })).toBeInTheDocument();
    const sent = calls.filter((c) => c.url.endsWith("/reports/preview"))[0].body;
    expect(sent).toMatchObject({ title: "Examination report", finding_uuids: null, include_drafts: false, include_notes: false, verify: true });
    expect(calls.some((c) => c.url.endsWith("/reports") && c.method === "POST")).toBe(false);

    await user.type(screen.getByLabelText("Limitations — your statement"), "x");
    expect(screen.queryByRole("region", { name: "5. Reviewed findings" })).toBeNull();
    expect(screen.getByText("Nothing previewed")).toBeInTheDocument();
  });

  it("offers only confirmed findings to choose from, and drafts only when asked for", async () => {
    const calls = install();
    const user = userEvent.setup();
    mount();
    await user.type(screen.getByLabelText("Title"), "R");
    await user.click(await screen.findByLabelText("Only the ones I choose"));
    expect(screen.getByLabelText(/Gate code/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/Unfinished/)).toBeNull();
    expect(screen.queryByLabelText(/Taken back/)).toBeNull();

    await user.click(screen.getByLabelText(/Also include drafts/));
    await user.click(screen.getByLabelText(/Unfinished/));
    await user.click(screen.getByLabelText(/Gate code/));
    // A draft that was chosen is not sent once drafts are no longer asked for.
    await user.click(screen.getByLabelText(/Also include drafts/));
    await user.click(screen.getByRole("button", { name: "Preview" }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/reports/preview"))).toBe(true));
    const sent = calls.filter((c) => c.url.endsWith("/reports/preview"))[0].body;
    expect(sent.finding_uuids).toEqual(["f-1"]);
    expect(sent.include_drafts).toBe(false);
  });

  it("offers every confirmed finding, also those behind the first page of the server", async () => {
    const calls = install();
    const plain = fetch;
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      if (!String(input).endsWith("/annotations/query")) return plain(input, init);
      const body = JSON.parse(String(init?.body));
      calls.push({ url: String(input), method: "POST", body });
      const newest = body.before_id ?? 701;
      const items = Array.from({ length: Math.min(500, newest - 1) }, (_, i) => newest - 1 - i).map((id) => ({
        id, item_uuid: `f-${id}`, kind: "finding", status: "confirmed", title: `Finding ${id}`, origin: "examiner",
      }));
      const least = items[items.length - 1].id;
      return json(200, { items, next_before_id: least > 1 ? least : null });
    });
    const user = userEvent.setup();
    mount();
    expect(await screen.findByText("Every confirmed finding (700)")).toBeInTheDocument();
    expect(calls.filter((c) => c.url.endsWith("/annotations/query")).map((c) => c.body)).toEqual([
      { kind: "finding", limit: 500 },
      { kind: "finding", limit: 500, before_id: 201 },
    ]);
    await user.click(screen.getByLabelText("Only the ones I choose"));
    expect(screen.getByText("0 of 700 chosen. A report holds at most 500.")).toBeInTheDocument();
    await user.click(screen.getByLabelText("Finding 1"));
    expect(screen.getByText("1 of 700 chosen. A report holds at most 500.")).toBeInTheDocument();
  });

  it("stores a report and goes to it", async () => {
    const calls = install();
    const user = userEvent.setup();
    mount();
    await user.type(screen.getByLabelText("Title"), "Examination report");
    await user.click(screen.getByLabelText(/Include my notes/));
    await user.type(screen.getByLabelText(/Only notes with this tag/), "todo");
    await user.click(screen.getByRole("button", { name: "Store report" }));
    await waitFor(() => expect(parseHash(window.location.hash)).toEqual({ path: "/reports", params: { report: UUID } }));
    const sent = calls.filter((c) => c.url.endsWith("/reports") && c.method === "POST")[0].body;
    expect(sent).toMatchObject({ title: "Examination report", include_notes: true, note_tag: "todo" });
  });

  it("shows a stored report as text, with its hash, and writes its files", async () => {
    stored = [meta];
    const calls = install();
    const user = userEvent.setup();
    const { container } = mount({ report: UUID });
    expect(await screen.findByRole("heading", { level: 2, name: HOSTILE })).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText("ab".repeat(32))).toBeInTheDocument();
    expect(screen.getByText(/drafted from a model's answer and are marked/)).toBeInTheDocument();
    expect(screen.getByText(/1 draft, marked as not approved/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "HTML" }));
    const dialog = await screen.findByRole("dialog");
    expect(calls.filter((c) => c.url.endsWith("/files"))[0].body).toEqual({ format: "html" });
    expect(within(dialog).getByText("CASE-001_20250320T100000_abc123.report.html")).toBeInTheDocument();
    expect(within(dialog).getByText("cd".repeat(32))).toBeInTheDocument();
    expect(within(dialog).getByText(/print it to PDF/)).toBeInTheDocument();
    const link = within(dialog).getByRole("link", { name: /Download the file/ });
    expect(link).toHaveAttribute("href", "/api/exports/CASE-001_20250320T100000_abc123.report.html");
    expect(link).toHaveAttribute("download");
    await user.click(within(dialog).getByRole("button", { name: "Close" }));

    // A refusal is said in the server's words; no file is offered.
    await user.click(screen.getByRole("button", { name: "DOCX" }));
    expect(await screen.findByText(/could not be written to the exports folder/)).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("shows an error and offers no file for a report the server refuses", async () => {
    stored = [meta];
    refused = { status: 409, code: "report_changed", message: "this stored report was changed after it was stored" };
    install();
    mount({ report: UUID });
    expect(await screen.findByText(/was changed after it was stored/)).toBeInTheDocument();
    for (const name of ["HTML", "DOCX", "CSV", "JSON"]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
    expect(screen.queryByText("ab".repeat(32))).toBeNull();
    expect(screen.queryByRole("region", { name: "5. Reviewed findings" })).toBeNull();
  });

  it("says when not every stored report is listed", async () => {
    stored = [meta];
    total = 203;
    install();
    const { unmount } = mount();
    expect(await screen.findByText("The case holds 203 stored reports. The newest 1 are listed here.")).toBeInTheDocument();
    unmount();
    total = 1;
    mount();
    expect(await screen.findByRole("button", { name: new RegExp("Gate code was shared") })).toBeInTheDocument();
    expect(screen.queryByText(/The case holds/)).toBeNull();
  });

  it("stores nothing in an archived case", async () => {
    archived = true;
    install();
    const user = userEvent.setup();
    mount();
    expect(await screen.findByText(/This case is archived/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Title"), "R");
    expect(screen.getByRole("button", { name: "Store report" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Preview" })).toBeEnabled();
  });

  it("is reached with g p", () => {
    expect(interpretKey("p", true)).toEqual({ type: "navigate", path: "/reports" });
  });
});
