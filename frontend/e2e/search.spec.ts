// Search and the source viewer, on the demonstration case.
import { DEMONSTRATION, openCase, originalFields, references, row, rows, search } from "./support/pages.ts";
import { expect, test } from "./support/test.ts";

test.beforeEach(async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Search");
});

test("a keyword search finds the records, says what it searched, and opens one", async ({ page }) => {
  await search(page, "Exact keyword", "gate code");
  const results = page.getByRole("region", { name: "Results", exact: true });
  await expect(results).toContainText(/Coverage: Every artifact in scope was scanned: the scope holds [1-9][0-9]*\./);
  // Two chat messages, and the second phone's database.
  await expect.poll(() => references(page, "Search results")).toEqual(["ART-5", "ART-6", "ART-90"]);
  await expect(rows(page, "Search results").first().getByText("gate code", { exact: true })).toBeVisible();

  await row(page, "Search results", "ART-5").click();
  const viewer = page.getByRole("region", { name: "Source record" });
  expect(await originalFields(viewer, "ART-5")).toEqual({
    "Message ID": "MSG-00005",
    Timestamp: "2025-03-14 08:35:00",
    From: "Idris Kalu",
    To: "Mara Voss",
    Body: "OK. Same gate code as last time?",
    Thread: "side",
    App: "ChatterBox",
    Attachment: "(empty)",
  });
  // The time as the source has it, and what was made of it under the zone chosen at import.
  await expect(viewer).toContainText("2025-03-14 12:35:00Z");
  await expect(viewer).toContainText("America/New_York");
  await expect(viewer).toContainText("SYN-EV-01 Phone (fictional)");
});

test("a search in one dataset says that it searched only that", async ({ page }) => {
  await page.getByRole("group", { name: "Datasets" }).getByRole("checkbox", { name: "messages.csv" }).check();
  await search(page, "Full-text", '"gate code"');
  await expect(page.getByRole("region", { name: "Results", exact: true })).toContainText(
    "Coverage: Full-text index searched across all 32 artifacts in scope.",
  );
  await expect.poll(() => references(page, "Search results")).toEqual(["ART-5", "ART-6"]);
});

test("a regular expression matches as one", async ({ page }) => {
  await search(page, "Regular expression", "MSG-0000[1-3]");
  await expect.poll(() => references(page, "Search results")).toEqual(["ART-1", "ART-2", "ART-3"]);
});

test("a search that finds nothing says so, and what it looked at", async ({ page }) => {
  await search(page, "Full-text", "zeppelin");
  const results = page.getByRole("region", { name: "Results", exact: true });
  await expect(results).toContainText("No records matched “zeppelin”");
  await expect(results).toContainText("not that the case contains nothing relevant");
  await expect(results).toContainText("Coverage: Full-text index searched across all 146 artifacts in scope.");
  await expect(rows(page, "Search results")).toHaveCount(0);
});
