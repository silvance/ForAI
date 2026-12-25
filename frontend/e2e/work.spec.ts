// What the examiner writes down about records, and where it is found again.
import { readFileSync } from "node:fs";
import path from "node:path";

import { fileURLToPath } from "node:url";

import { goTo, openCase, originalFields, references, row, rows, search } from "./support/pages.ts";
import { expect, test } from "./support/test.ts";
import { MESSAGES } from "./support/workbench.ts";

const REPOSITORY = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");

test("a bookmark, a note that quotes the record, and a finding that is confirmed", async ({ page, server, workbench }) => {
  const mine = await workbench.newCase("Notes");
  await workbench.importFile(mine, "messages.csv", readFileSync(path.join(server.samples, "messages.csv")), MESSAGES);
  await openCase(page, mine.label, "Search");
  await row(page, "Records", "ART-5").click();
  const viewer = page.getByRole("region", { name: "Source record" });

  const bookmark = viewer.getByRole("button", { name: "Bookmark", exact: true });
  await expect(bookmark).toHaveAttribute("aria-pressed", "false");
  await bookmark.click();
  await expect(viewer.getByRole("button", { name: "Bookmarked" })).toHaveAttribute("aria-pressed", "true");

  // Text selected in the record becomes the quotation. Selected with the mouse, as only a
  // browser does it: pressing the button must not take the selection away first.
  const said = viewer.getByLabel("Original record fields").getByText("OK. Same gate code as last time?", { exact: true });
  await said.click({ clickCount: 3 });
  await viewer.getByRole("button", { name: "Add note" }).click();
  const note = page.getByRole("dialog", { name: "New note" });
  await expect(note.getByRole("textbox", { name: "Quoted text from ART-5" })).toHaveValue("OK. Same gate code as last time?");
  await note.getByRole("textbox", { name: "Note", exact: true }).fill("Ask who else has this code.");
  await note.getByRole("button", { name: "Save note" }).click();
  await expect(note).toHaveCount(0);

  await viewer.getByRole("button", { name: "Draft finding" }).click();
  const draft = page.getByRole("dialog", { name: "New finding" });
  await draft.getByRole("textbox", { name: "Title" }).fill("The code was used before");
  await draft.getByRole("textbox", { name: "Statement" }).fill("The message asks for the same code as last time.");
  await draft.getByRole("button", { name: "Save draft finding" }).click();
  await expect(draft).toHaveCount(0);
  await expect(viewer).toContainText("draft — not confirmed");

  await goTo(page, "Notes");
  const list = "Notes, bookmarks and findings, most recently changed first";
  await expect(rows(page, list)).toHaveCount(3);
  await expect(rows(page, list).nth(0)).toContainText(/Finding.*draft — not confirmed.*The code was used before.*ART-5.*Demo Examiner/s);
  await expect(rows(page, list).nth(1)).toContainText(/Note.*Ask who else has this code\..*ART-5/s);
  await expect(rows(page, list).nth(2)).toContainText(/Bookmark.*ART-5/s);

  await rows(page, list).nth(0).click();
  const detail = page.getByRole("region", { name: "Detail" });
  await expect(detail).toContainText("Not confirmed by an examiner.");
  await detail.getByRole("button", { name: /^Confirm/ }).click();
  await page.getByRole("dialog").getByRole("button", { name: /^Confirm/ }).click();
  await expect(detail).toContainText("confirmed by examiner");
  await expect(rows(page, list).filter({ hasText: "The code was used before" })).toContainText("confirmed by examiner");
  await expect(detail).not.toContainText("Not confirmed by an examiner.");

  // Both versions are kept, and the quotation stands as it was checked against the record.
  const stored = await workbench.post<{ items: { kind: string; status: string; version: number; links: { id: number; quote: string }[] }[] }>(
    `/api/cases/${mine.uuid}/annotations/query`,
    { limit: 50 },
  );
  expect(stored.items.map((item) => [item.kind, item.status, item.version])).toEqual([
    ["finding", "confirmed", 2],
    ["note", "active", 1],
    ["bookmark", "active", 1],
  ]);
  expect(stored.items[1].links).toMatchObject([{ id: 5, quote: "OK. Same gate code as last time?" }]);

  // The bookmark is a filter of the search.
  await goTo(page, "Search");
  await page.getByRole("checkbox", { name: "Bookmarked only" }).check();
  await expect(page.getByRole("region", { name: "Results", exact: true })).toContainText("1 record(s) match the current filters");
  await expect(row(page, "Records", "ART-5")).toBeVisible();
});

test("an import takes the importer and the evidence item that were chosen in the dialog, also none", async ({ page, guard, workbench }) => {
  const mine = await workbench.newCase("Choices");
  for (const number of ["E1", "E2"]) await workbench.post(`/api/cases/${mine.uuid}/evidence`, { evidence_number: number });
  await openCase(page, mine.label, "Evidence");
  // Lines of text under an ending that no importer knows.
  const file = { name: "service.dat", mimeType: "application/octet-stream", buffer: Buffer.from("service started\nservice stopped\n") };
  await page.getByLabel("Link to evidence item").selectOption({ label: "E1" });
  guard.expect("console error", /status of 422 .*\/preview\)$/);
  await page.getByLabel("Evidence file").setInputFiles(file);
  const wizard = page.getByRole("dialog", { name: "Import service.dat" });
  await expect(wizard.getByRole("alert")).toContainText("No importer recognises this file.");
  const start = wizard.getByRole("button", { name: "Start ingestion" });
  await expect(start).toBeDisabled();
  await wizard.getByLabel("Importer").selectOption({ label: "Plain text (lines or paragraphs)" });
  await expect(wizard.getByRole("cell", { name: "service stopped" }).first()).toBeVisible();
  await expect(wizard.getByLabel("Evidence item")).toHaveValue(/\d/);
  await wizard.getByLabel("Evidence item").selectOption({ label: "— not linked —" });
  await start.click();
  await expect(wizard).toHaveCount(0);
  const datasets = page.getByRole("table", { name: "Datasets" });
  await expect(datasets).toContainText("complete");
  const listed = async () =>
    (await workbench.get<{ datasets: { importer: string; evidence_number: string | null }[] }>(`/api/cases/${mine.uuid}/datasets`)).datasets;
  expect(await listed()).toMatchObject([{ importer: "text_lines", evidence_number: null }]);

  // The same file again, under the other item: the page says what became of that choice.
  await page.getByLabel("Link to evidence item").selectOption({ label: "E2" });
  guard.expect("console error", /status of 422 .*\/preview\)$/);
  await page.getByLabel("Evidence file").setInputFiles(file);
  await expect(wizard).toContainText("This file is already registered in this case, under evidence item E1. Your choice of evidence item E2 was not applied");
  await expect(wizard.getByRole("alert")).toContainText("No importer recognises this file.");
});

test("a structured export of LITMUS is recognised, and its machine translation is shown as one", async ({ page, workbench }) => {
  // The export that LITMUS's own code wrote from a made-up report (backend/tests/data/README.md).
  const file = path.join(REPOSITORY, "backend", "tests", "data", "litmus", "Report.en.json");
  const mine = await workbench.newCase("Translated report");
  await openCase(page, mine.label, "Evidence");
  await page.getByLabel("Evidence file").setInputFiles({ name: "Report.en.json", mimeType: "application/json", buffer: readFileSync(file) });
  const wizard = page.getByRole("dialog", { name: "Import Report.en.json" });
  // Proposed before the importer that reads any JSON file, and with what it does not do.
  await expect(wizard.getByLabel("Importer")).toHaveValue("litmus_export");
  await expect(wizard).toContainText("an unreviewed machine translation made by LITMUS");
  await expect(wizard).toContainText("the translated copy and the pictures it names are not opened");
  await wizard.getByRole("button", { name: "Start ingestion" }).click();
  await expect(wizard).toHaveCount(0);
  await expect(page.getByRole("table", { name: "Datasets" })).toContainText("complete");

  // Text that LITMUS read out of a picture is found, in the record of the attachment.
  await goTo(page, "Search");
  const viewer = page.getByRole("region", { name: "Source record" });
  const searched = viewer.getByLabel("Searched text of the record");
  let shown = "";
  /** Opens the one record that holds this text, once the list is the answer to this search. */
  const theOneWith = async (text: string): Promise<Record<string, string>> => {
    await search(page, "Exact keyword", text);
    await expect
      .poll(async () => {
        const found = await references(page, "Search results");
        return found.length === 1 && found[0] !== shown;
      })
      .toBe(true);
    [shown] = await references(page, "Search results");
    await row(page, "Search results", shown).click();
    return originalFields(viewer, shown);
  };
  // The record view lists the stored original, under the export's own names ...
  expect((await theOneWith("Gate code 4471")).attachment).toContain('"file_name": "22.pic"');
  // ... and, on request, the text that is searched, under the importer's.
  await viewer.getByText("Text of the record as it is searched").click();
  await expect(searched).toContainText("type: attachment");
  await expect(searched).toContainText("text_read_from_picture: 仓库钥匙在花盆下面\nGate code 4471");

  // A message that LITMUS translated: the export's own mark in the record, the importer's name where it is searched.
  expect(await theOneWith("<zh: 你好")).toMatchObject({ machine_translation: "true", translation_status: "machine_translated" });
  await viewer.getByText("Text of the record as it is searched").click();
  await expect(searched).toContainText("machine_translated_text: <zh: 你好，明天九点在三号码头见。>");
  // One it did not translate repeats the original in the export; that is not given as a translation.
  expect(await theOneWith("ყველაფერი")).toMatchObject({ machine_translation: "false", translated_text: "ყველაფერი მზად არის" });
  await viewer.getByText("Text of the record as it is searched").click();
  await expect(searched).toContainText("text: ყველაფერი მზად არის");
  await expect(searched).not.toContainText("machine_translated_text");
});
