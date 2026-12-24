// What the examiner writes down about records, and where it is found again.
import { readFileSync } from "node:fs";
import path from "node:path";

import { goTo, openCase, row, rows } from "./support/pages.ts";
import { expect, test } from "./support/test.ts";
import { MESSAGES } from "./support/workbench.ts";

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
