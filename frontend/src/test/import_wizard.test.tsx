// The import dialog: the evidence item and the importer are what the examiner chose, and a
// file that is registered already says so.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { EvidenceItem, SourceFile } from "../api/types";
import { ImportWizard } from "../components/ImportWizard";
import { AppProvider } from "../state/app";

const HOSTILE = '<img src=x onerror="alert(1)">';
const ITEMS = [
  { id: 1, evidence_number: "E1", description: "phone", item_type: "", notes: "", created_at: "", created_by: "" },
  { id: 2, evidence_number: "E2", description: "laptop", item_type: "", notes: "", created_at: "", created_by: "" },
] as EvidenceItem[];
const SOURCE: SourceFile = {
  id: 5, evidence_item_id: 1, original_filename: "service.dat", original_path: null, stored_path: "x", size_bytes: 9,
  sha256: "ab".repeat(32), detected_format: "", detected_encoding: "", registered_at: "2025-01-01T00:00:00Z",
};
const MAPPING = {
  artifact_type: "record", artifact_type_field: null, timestamp_field: null, extra_timestamp_fields: [], title_field: null,
  actor_field: null, recipients_field: null, original_id_field: null, original_path_field: null, exclude_from_text: [],
  timestamps: { timezone: "unknown", date_order: "auto", epoch: "auto" },
};
const LABELS: Record<string, string> = { csv_generic: "Delimited text (CSV/TSV)", text_lines: "Plain text", xlsx_sheet: "Workbook" };

let recognised: string[];
let sent: { url: string; body: Record<string, unknown> }[];

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

beforeEach(() => {
  recognised = ["csv_generic"];
  sent = [];
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const body = init?.body ? JSON.parse(String(init.body)) : {};
    if (init?.method === "POST") sent.push({ url, body });
    if (url === "/api/importers") {
      return json(200, { importers: Object.entries(LABELS).map(([name, label]) => ({ name, label, version: "1", extensions: [] })) });
    }
    if (url.endsWith("/sources/5/preview")) {
      const name: string | undefined = body.importer ?? recognised[0];
      if (!name) return json(422, { error: { code: "importer_not_recognised", message: "no importer recognises this file; choose one explicitly" } });
      if (name === "xlsx_sheet") return json(422, { error: { code: "invalid", message: "this is not a workbook" } });
      return json(200, {
        source: SOURCE, importer: { name, label: LABELS[name], version: "1" },
        candidates: recognised.map((n) => ({ name: n, label: LABELS[n], confidence: 0.9, format: "x" })),
        options: { encoding: "utf-8" }, choices: { encoding: ["utf-8"] }, fields: ["text"],
        records: [{ locator: "line:1", fields: { text: `read by ${name}` }, warnings: [], injection_flags: [],
          normalised: { artifact_type: "record", title: null, actor: null, recipients: null, original_id: null,
            original_path: null, ts_utc: null, ts_original: null, ts_status: "absent", ts_tz: null, ts_precision: null } }],
        suggested_mapping: MAPPING, mapping: MAPPING, mapping_missing_fields: [], notes: [],
      });
    }
    if (url.endsWith("/sources/5/ingest")) return json(202, { dataset_id: 1, job_id: 1 });
    return json(404, { error: { code: "not_found", message: url } });
  });
});
afterEach(() => vi.unstubAllGlobals());

function open(source: Partial<SourceFile> = {}) {
  const onStarted = vi.fn();
  render(
    <AppProvider>
      <ImportWizard caseUuid="c1" source={{ ...SOURCE, ...source }} evidenceItems={ITEMS} onClose={() => undefined} onStarted={onStarted} />
    </AppProvider>,
  );
  return onStarted;
}
const started = () => sent.find((c) => c.url.endsWith("/ingest"))?.body;

it("sends the evidence item that was chosen, and none when none was", async () => {
  const onStarted = open();
  const item = await screen.findByLabelText("Evidence item");
  expect(item).toHaveValue("1"); // the file's own, until something else is chosen
  await userEvent.selectOptions(item, "— not linked —");
  await userEvent.click(screen.getByRole("button", { name: "Start ingestion" }));
  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  // Said, not left out: only what is left out is taken from the file.
  expect(started()).toHaveProperty("evidence_item_id", null);
});

it("offers every importer for a file that none recognises, and imports with the one chosen", async () => {
  recognised = [];
  const onStarted = open();
  expect(await screen.findByText(/No importer recognises this file\. If you know what it holds, choose the importer/)).toBeInTheDocument();
  const start = screen.getByRole("button", { name: "Start ingestion" });
  expect(start).toBeDisabled();
  const importer = await screen.findByLabelText("Importer");
  expect(importer).toHaveValue("");
  expect(within(importer).getAllByRole("option").map((o) => o.textContent)).toEqual(["Choose…", ...Object.values(LABELS)]);

  // One that cannot read it says why; nothing can be started.
  await userEvent.selectOptions(importer, "xlsx_sheet");
  expect(await screen.findByText("this is not a workbook")).toBeInTheDocument();
  expect(start).toBeDisabled();
  await userEvent.selectOptions(importer, "text_lines");
  expect(await screen.findByText("read by text_lines")).toBeInTheDocument();
  expect(screen.queryByText("this is not a workbook")).toBeNull();
  expect(importer).toHaveValue("text_lines");
  await userEvent.click(start);
  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  expect(started()).toMatchObject({ importer: "text_lines", options: { encoding: "utf-8" } });
});

it("lets another importer be chosen than the one that recognised the file, and never mixes the two", async () => {
  open();
  const importer = await screen.findByLabelText("Importer");
  expect(importer).toHaveValue("csv_generic");
  expect(within(within(importer).getByRole("group", { name: "Do not recognise this file" })).getAllByRole("option")).toHaveLength(2);
  await userEvent.selectOptions(importer, "xlsx_sheet");
  expect(await screen.findByText("this is not a workbook")).toBeInTheDocument();
  // What the first importer made of the file is not shown, and cannot be started, under the second.
  expect(screen.queryByText("read by csv_generic")).toBeNull();
  expect(screen.getByRole("button", { name: "Start ingestion" })).toBeDisabled();
});

it("offers the importers also when the one that recognised the file cannot read it", async () => {
  recognised = ["xlsx_sheet"];
  open();
  expect(await screen.findByText("this is not a workbook")).toBeInTheDocument();
  const importer = await screen.findByLabelText("Importer");
  // Which of them recognised the file is not known then, so nothing is said of it.
  expect(within(importer).queryByRole("group", { name: "Do not recognise this file" })).toBeNull();
  await userEvent.selectOptions(importer, "text_lines");
  expect(await screen.findByText("read by text_lines")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("button", { name: "Start ingestion" })).toBeEnabled());
});

it("says under which item a file is registered already, and that another choice was not applied", async () => {
  const notice = `This file is already registered in this case, under evidence item ${HOSTILE}. Your choice was not applied.`;
  open({ already_registered: true, notice, evidence_choice_ignored: true });
  const said = await screen.findByText(notice);
  expect(said.closest(".note")).toHaveClass("warn");
  expect(document.querySelector("img")).toBeNull();
});
