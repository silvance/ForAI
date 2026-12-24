// The audit log: what was done stands there under the examiner's name, and it verifies.
import { readFileSync } from "node:fs";
import path from "node:path";

import { goTo, openCase, row, rows } from "./support/pages.ts";
import { expect, test } from "./support/test.ts";
import { MESSAGES } from "./support/workbench.ts";

test("what was done is listed under the examiner, and verification says what it covers", async ({ page, server, workbench }) => {
  const mine = await workbench.newCase("Audited");
  await workbench.importFile(mine, "messages.csv", readFileSync(path.join(server.samples, "messages.csv")), MESSAGES);
  await openCase(page, mine.label, "Search");
  await row(page, "Records", "ART-6").click();
  await page.getByRole("button", { name: "Bookmark", exact: true }).click();
  await expect(page.getByRole("button", { name: "Bookmarked" })).toBeVisible();

  await goTo(page, "Audit Log");
  const table = "Audit log entries, newest first";
  await expect(rows(page, table).first()).toContainText(/Demo Examiner.*annotation\.saved/s);
  for (const action of ["case.created", "source.registered", "dataset.ingested"]) {
    await expect(rows(page, table).filter({ hasText: action }).first()).toContainText("Demo Examiner");
  }
  await rows(page, table).first().click();
  await expect(page.getByRole("region", { name: "Entry detail" })).toContainText("bookmark");
  await expect(page.getByRole("region", { name: "Entry detail" })).toContainText("DEMO-1");

  const entries = page.getByRole("region", { name: "Audit entries" });
  await entries.getByRole("button", { name: "Verify log and records" }).click();
  await expect(entries).toContainText("No problems found.");
  await expect(entries).toContainText(/\d+ log entries, 0 AI run records and 32 stored records in 1 dataset\(s\) checked/);
  await entries.getByText("What this check covers").click();
  await expect(entries.getByText("Not covered", { exact: true })).toBeVisible();
  await expect(entries.getByRole("listitem").first()).toBeVisible();

  // The head on the page is the one the server has, and every entry hangs on the one before.
  const stored = await workbench.get<{
    head: { seq: number; hash: string };
    entries: { seq: number; entry_hash: string; prev_hash: string }[];
  }>(`/api/cases/${mine.uuid}/audit?newest_first=true&limit=200`);
  await entries.getByRole("button", { name: "Refresh audit log" }).click();
  await expect(entries).toContainText(`#${stored.head.seq} · ${stored.head.hash}`);
  expect(stored.entries[0].entry_hash).toBe(stored.head.hash);
  for (let at = 1; at < stored.entries.length; at += 1) {
    expect(stored.entries[at - 1].prev_hash).toBe(stored.entries[at].entry_hash);
  }

  await entries.getByRole("searchbox", { name: "Action starts with" }).fill("annotation.");
  await entries.getByRole("button", { name: "Filter" }).click();
  await expect(rows(page, table)).toHaveCount(1);
});
