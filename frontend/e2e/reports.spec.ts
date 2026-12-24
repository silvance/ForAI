// A report: composed on the page, stored, written as a file, downloaded and opened.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import path from "node:path";

import type { Page } from "@playwright/test";

import { foreignElements, openCase } from "./support/pages.ts";
import { expect, test } from "./support/test.ts";
import { MESSAGES } from "./support/workbench.ts";

const STATEMENT = 'The sender asks for the same code. <script>alert("from a finding")</script>';

/** Write the stored report on show as an HTML file and download it as the page offers it. */
async function writeAndDownload(page: Page): Promise<{ name: string; content: Buffer; sha256: string }> {
  await page.getByRole("button", { name: "HTML", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "File written" });
  const said = await dialog.innerText();
  const downloading = page.waitForEvent("download");
  await dialog.getByRole("link", { name: "Download the file" }).click();
  const download = await downloading;
  expect(await download.failure()).toBeNull();
  const content = readFileSync(await download.path());
  await dialog.getByRole("button", { name: "Close", exact: true }).click();
  const name = download.suggestedFilename();
  expect(said).toContain(name);
  return { name, content, sha256: /\b[0-9a-f]{64}\b/.exec(said)?.[0] ?? "" };
}

test("a report holds the confirmed finding, and its file is the same each time", async ({ page, context, server, workbench }) => {
  const mine = await workbench.newCase("Report");
  await workbench.importFile(mine, "messages.csv", readFileSync(path.join(server.samples, "messages.csv")), MESSAGES);
  const write = (title: string) =>
    workbench.post<{ item: { item_uuid: string; version: number } }>(`/api/cases/${mine.uuid}/annotations`, {
      kind: "finding",
      title,
      body: STATEMENT,
      links: [{ type: "artifact", id: 5, quote: "Same gate code as last time?" }],
    });
  const finding = await write("The code was used before");
  await write("Only a draft");
  await workbench.put(`/api/cases/${mine.uuid}/annotations/${finding.item.item_uuid}`, {
    expected_version: finding.item.version,
    status: "confirmed",
  });

  await openCase(page, mine.label, "Reports");
  await expect(page.getByRole("main")).toContainText("No report has been stored");
  await page.getByRole("textbox", { name: "Title" }).fill("Gate code (browser test)");
  await page.getByRole("textbox", { name: "Examination scope — your statement" }).fill("The chat export only.");
  await expect(page.getByRole("radio", { name: "Every confirmed finding (1)" })).toBeChecked();
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  const preview = page.getByRole("region", { name: "Preview" });
  await expect(preview).toContainText("1 confirmed finding");
  await expect(preview).toContainText("The code was used before");
  await expect(preview).not.toContainText("Only a draft");
  await page.getByRole("button", { name: "Store report" }).click();

  const stored = page.getByRole("region", { name: "Stored report", exact: true });
  await expect(stored).toContainText("Gate code (browser test)");
  await expect(stored).toContainText("Same gate code as last time?");

  const first = await writeAndDownload(page);
  expect(first.name).toMatch(new RegExp(`^${mine.number}.*\\.html$`));
  expect(first.sha256).toBe(createHash("sha256").update(first.content).digest("hex"));
  const html = first.content.toString("utf-8");
  expect(html).toContain("The code was used before");
  expect(html).toContain("Same gate code as last time?");
  expect(html).toContain("The chat export only.");
  expect(html).not.toContain("Only a draft");
  expect(html).not.toMatch(/<script/i);

  // Read by a browser, the file is the report: the statement is text, nothing else is
  // fetched, and nothing runs.
  const reader = await context.newPage();
  await reader.setContent(html);
  await expect(reader.getByText(STATEMENT)).toBeVisible();
  await expect(reader.getByRole("heading", { name: /The code was used before/ })).toBeVisible();
  expect(await foreignElements(reader)).toEqual([]);
  await reader.close();

  // The case goes on; the stored report, and so its file, does not change.
  await workbench.post(`/api/cases/${mine.uuid}/annotations`, { kind: "note", body: "Written after the report." });
  const second = await writeAndDownload(page);
  expect(second.sha256).toBe(first.sha256);
  expect(second.content.equals(first.content)).toBe(true);
});
