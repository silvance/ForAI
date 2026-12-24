// A case leaves the workbench as an archive, is deleted, and comes back from it.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import path from "node:path";

import { goTo, openCase, originalFields, row } from "./support/pages.ts";
import { expect, test } from "./support/test.ts";
import { MESSAGES, type Case, type Workbench } from "./support/workbench.ts";

async function records(workbench: Workbench, one: Case): Promise<string[]> {
  const { items } = await workbench.post<{ items: { id: number }[] }>(`/api/cases/${one.uuid}/artifacts/query`, { limit: 200 });
  const out = [];
  for (const { id } of items) {
    const record = await workbench.get<{ original_json: string; record_sha256: string }>(`/api/cases/${one.uuid}/artifacts/${id}`);
    out.push(`${id} ${record.record_sha256} ${record.original_json}`);
  }
  return out;
}

test("a case is exported, deleted, imported again, and nothing of it is lost", async ({ page, server, workbench }) => {
  const mine = await workbench.newCase("There and back");
  await workbench.importFile(mine, "messages.csv", readFileSync(path.join(server.samples, "messages.csv")), MESSAGES);
  const before = await records(workbench, mine);
  expect(before).toHaveLength(server.records["messages.csv"]);

  await openCase(page, mine.label, "Cases");
  const listed = page.getByRole("table", { name: "Cases" }).getByRole("row").filter({ hasText: mine.number });
  await listed.getByRole("button", { name: "Export" }).click();
  const exported = page.getByRole("dialog", { name: "Case export created" });
  const said = await exported.innerText();
  const downloading = page.waitForEvent("download");
  await exported.getByRole("link", { name: "Download archive" }).click();
  const download = await downloading;
  expect(download.suggestedFilename()).toMatch(new RegExp(`^${mine.number}.*\\.zip$`));
  const archive = readFileSync(await download.path());
  expect(said).toContain(createHash("sha256").update(archive).digest("hex"));
  await exported.getByRole("button", { name: "Close", exact: true }).click();

  await listed.getByRole("button", { name: "Delete…" }).click();
  const dialog = page.getByRole("dialog", { name: `Delete case ${mine.number}` });
  const really = dialog.getByRole("button", { name: "Delete case permanently" });
  await expect(really).toBeDisabled();
  await dialog.getByRole("textbox").fill(mine.number.slice(0, -1));
  await expect(really).toBeDisabled();
  await dialog.getByRole("textbox").fill(mine.number);
  await really.click();
  await expect(listed).toHaveCount(0);
  await expect(page.getByRole("status").filter({ hasText: `Case ${mine.number} deleted. 1 file(s) exported from it` })).toBeVisible();
  const { cases } = await workbench.get<{ cases: { case_uuid: string }[] }>("/api/cases");
  expect(cases.map((one) => one.case_uuid)).not.toContain(mine.uuid);

  await page.getByLabel("Case archive file").setInputFiles({
    name: download.suggestedFilename(),
    mimeType: "application/zip",
    buffer: archive,
  });
  await expect(page.getByRole("main")).toContainText(`Imported case ${mine.number} — There and back.`);
  await expect(page.getByRole("main")).toContainText(/Integrity check: no problems found \(\d+ log entries, 32 records/);
  await page.getByRole("main").getByRole("button", { name: "Open case" }).click();
  await expect(page.getByRole("banner")).toContainText("32 records");
  await goTo(page, "Search");
  await row(page, "Records", "ART-9").click();
  const viewer = page.getByRole("region", { name: "Source record" });
  expect((await originalFields(viewer, "ART-9")).Body).toBe("¿Puedes cubrir mi turno el sábado? Tengo que ir a Córdoba.");
  expect(await records(workbench, mine)).toEqual(before);
});

test("an archived case can be read and not changed", async ({ page, server, workbench }) => {
  const mine = await workbench.newCase("Closed");
  await workbench.importFile(mine, "messages.csv", readFileSync(path.join(server.samples, "messages.csv")), MESSAGES);
  await openCase(page, mine.label, "Cases");
  const listed = page.getByRole("table", { name: "Cases" }).getByRole("row").filter({ hasText: mine.number });
  await listed.getByRole("button", { name: "Archive" }).click();
  await expect(listed.getByRole("cell", { name: "archived" })).toBeVisible();
  await goTo(page, "Search");
  await expect(page.getByRole("main")).toContainText("ARCHIVED — read-only.");
  await row(page, "Records", "ART-5").click();
  await expect(page.getByRole("button", { name: "Bookmark", exact: true })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Add note" })).toBeDisabled();
});
