// A workbench as it is after installation, up to the first records of a case - every step
// on the page. The steps are one story: each needs what the one before it left on the
// server, so they run in order and stop at the first that fails.
import { readFileSync } from "node:fs";
import path from "node:path";

import type { Locator, Page } from "@playwright/test";

import { goTo, openCase, originalFields, row } from "./support/pages.ts";
import { expect, test } from "./support/test.ts";

test.use({ serverKind: "empty" });
test.describe.configure({ mode: "serial" });

const CASE = "FIRST-1 — Harbor Lane, first look";
const FILLER = 40_000;
/** What the browser writes on its console when Settings asks for models and none answers. */
const NO_MODEL_SERVER = /status of 503 .*\/api\/inference\/models\)$/;

function dataset(page: Page, name: string): Locator {
  return page.getByRole("table", { name: "Datasets" }).getByRole("row").filter({ hasText: name });
}

test("nothing can be done under nobody's name: the examiner profile is asked for", async ({ page, guard }) => {
  await page.goto("/");
  const main = page.getByRole("main");
  await expect(main).toContainText("No examiner profile is set.");
  await expect(page.getByRole("banner")).toContainText("No examiner profile");
  await goTo(page, "Evidence");
  await expect(main).toContainText("No case is open");

  // The server refuses, whatever the page offers.
  await goTo(page, "Cases");
  await expect(main).toContainText("No cases yet.");
  await main.getByRole("button", { name: "New case" }).click();
  const dialog = page.getByRole("dialog", { name: "New case" });
  await dialog.getByRole("textbox", { name: "Case number" }).fill("FIRST-0");
  await dialog.getByRole("textbox", { name: "Case name" }).fill("Refused");
  guard.expect("console error", /status of 428 .*\/api\/cases\)/);
  await dialog.getByRole("button", { name: "Create case" }).click();
  guard.expect("console error", NO_MODEL_SERVER);
  await dialog.getByRole("alert").getByRole("link", { name: "Open Settings" }).click();
  await expect(main).toContainText("The model list could not be loaded");

  const profile = page.getByRole("form", { name: "Examiner profile" });
  await profile.getByRole("textbox", { name: "Examiner name" }).fill("Ada Browser");
  await profile.getByRole("textbox", { name: "Examiner ID / badge" }).fill("E2E-7");
  await profile.getByRole("button", { name: "Save examiner profile" }).click();
  await expect(page.getByRole("banner")).toContainText("Ada Browser (E2E-7)");
  await expect(main).not.toContainText("No examiner profile is set.");
});

test("a model is chosen from those the local server has", async ({ page, server, workbench, guard }) => {
  await page.goto("/");
  await expect(page.getByRole("contentinfo", { name: "Status bar" })).toContainText("Inference: offline");
  guard.expect("console error", NO_MODEL_SERVER);
  await goTo(page, "Settings");
  await expect(page.getByRole("main")).toContainText("The model list could not be loaded");
  const settings = page.getByRole("form", { name: "Inference settings" });
  await settings.getByRole("textbox", { name: "Base URL" }).fill(server.model);
  await settings.getByRole("button", { name: "Save inference settings" }).click();
  await expect(page.getByRole("contentinfo", { name: "Status bar" })).toContainText("Inference: connected");
  const chat = settings.getByRole("combobox", { name: "Chat model" });
  // A model that runs on somebody else's machine is listed and cannot be chosen.
  await expect(chat.getByRole("option", { name: /^big-remote:cloud .* remote, not permitted$/ })).toBeDisabled();
  await chat.selectOption("fake-chat:latest");
  // What each kind of work asks of a model, and what this server says of the models it has itself.
  await settings.getByText("Which model for which work").click();
  await expect(settings.getByRole("table", { name: "What each kind of work asks of a model" })).toContainText("Translations");
  const reported = settings.getByRole("table", { name: "What the server reports about its models" });
  await expect(reported).toContainText("fake-chat:latest");
  await expect(reported).not.toContainText("big-remote:cloud");
  await settings.getByRole("button", { name: "Save inference settings" }).click();
  await expect(page.getByRole("contentinfo", { name: "Status bar" })).toContainText("Chat: fake-chat:latest");
  const stored = await workbench.get<{ inference: { chat_model: string } }>("/api/settings");
  expect(stored.inference.chat_model).toBe("fake-chat:latest");
  // What the configuration decides about the way to that server, as the page says it.
  const policy = page.getByRole("region", { name: "Workstation policy (read-only)" });
  await expect(policy).toContainText("not encrypted, and it does not leave this machine");
  await expect(policy).toContainText("Certificate file for the model server");
});

test("a case is created", async ({ page, workbench }) => {
  await page.goto("/");
  await goTo(page, "Cases");
  await page.getByRole("button", { name: "New case" }).click();
  const dialog = page.getByRole("dialog", { name: "New case" });
  await dialog.getByRole("textbox", { name: "Case number" }).fill("FIRST-1");
  await dialog.getByRole("textbox", { name: "Case name" }).fill("Harbor Lane, first look");
  await dialog.getByRole("textbox", { name: "Description" }).fill("Fictional.");
  await dialog.getByRole("button", { name: "Create case" }).click();
  // It is open, on the page where files are imported.
  await expect(page.getByLabel("Case", { exact: true }).getByRole("option", { selected: true })).toHaveText(CASE);
  await expect(page.getByRole("table", { name: "Datasets" })).toContainText("No datasets yet.");
  const { cases } = await workbench.get<{ cases: { case_number: string }[] }>("/api/cases");
  expect(cases.map((one) => one.case_number)).toEqual(["FIRST-1"]);
});

test("a file is chosen, previewed, mapped and imported", async ({ page, server }) => {
  await openCase(page, CASE, "Evidence");
  const choosing = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Choose file…" }).click();
  await (await choosing).setFiles(path.join(server.samples, "messages.csv"));

  const wizard = page.getByRole("dialog", { name: "Import messages.csv" });
  await expect(wizard.getByRole("combobox", { name: "Importer" })).toContainText(/Delimited|CSV/i);
  const first = wizard.getByRole("table").getByRole("row").nth(1);
  // Without a zone the time is kept as it is written, and marked.
  await wizard.getByRole("button", { name: "unknown", exact: true }).click();
  await expect(first).toContainText("zone unknown");
  await wizard.getByRole("textbox", { name: "Artifact type (fixed)" }).fill("chat message");
  await wizard.getByRole("combobox", { name: "Primary timestamp" }).selectOption("Timestamp");
  await wizard.getByRole("combobox", { name: "Actor / sender" }).selectOption("From");
  await wizard.getByRole("textbox", { name: "Time zone of values without an offset" }).fill("America/New_York");
  // What the mapping makes of the first record, before anything is stored.
  await expect(first).toContainText("2025-03-14 12:00:00Z");
  await expect(first.getByRole("cell", { name: "chat message" })).toBeVisible();
  await expect(first).toContainText("Harbor Lane Dispatch");
  await wizard.getByRole("button", { name: "Start ingestion" }).click();
  await expect(wizard).toHaveCount(0);

  const imported = dataset(page, "messages.csv");
  await expect(imported.getByRole("cell", { name: "complete", exact: true })).toBeVisible();
  await expect(imported.getByRole("cell").nth(2)).toHaveText(String(server.records["messages.csv"]));
  await expect(page.getByRole("banner")).toContainText(`${server.records["messages.csv"]} records · 1 datasets`);

  await goTo(page, "Search");
  await row(page, "Records", "ART-1").click();
  const viewer = page.getByRole("region", { name: "Source record" });
  expect((await originalFields(viewer, "ART-1")).Timestamp).toBe("2025-03-14 08:00:00");
  await expect(viewer).toContainText("2025-03-14 12:00:00Z");
});

test("a file is dropped on the page, and its import shows how far it is", async ({ page }) => {
  const lines = ["Id,When,Text"];
  for (let n = 1; n <= FILLER; n += 1) {
    const at = new Date(Date.UTC(2025, 0, 1) + n * 1000).toISOString();
    lines.push(`F-${n},${at},Routine note ${n} about the gate schedule`);
  }
  await openCase(page, CASE, "Evidence");
  const dropped = await page.evaluateHandle((text) => {
    const data = new DataTransfer();
    data.items.add(new File([text], "filler.csv", { type: "text/csv" }));
    return data;
  }, `${lines.join("\r\n")}\r\n`);
  const target = page.getByLabel("Drop a file here to import");
  await target.dispatchEvent("dragover", { dataTransfer: dropped });
  await target.dispatchEvent("drop", { dataTransfer: dropped });

  const wizard = page.getByRole("dialog", { name: "Import filler.csv" });
  await expect(wizard).toContainText("F-1");
  await wizard.getByRole("button", { name: "Start ingestion" }).click();
  const job = page.getByRole("table", { name: "Jobs" }).getByRole("row").nth(1);
  await expect(job.getByRole("progressbar", { name: "Progress" })).toBeVisible();
  await expect(job).toContainText("complete", { timeout: 120_000 });
  await expect(job.getByRole("progressbar")).toHaveCount(0);
  await expect(job).toContainText("40000 records ingested");
  // How far an import is, is counted in bytes of the file, and says so: both numbers are its size.
  await expect(job.getByRole("cell").nth(2)).toHaveText(/^([0-9,]+) \/ \1 bytes$/);
  await expect(dataset(page, "filler.csv").getByRole("cell").nth(2)).toHaveText("40,000");
  await expect(page.getByRole("contentinfo", { name: "Status bar" })).toContainText("No jobs running");
});

test("the same file a second time is asked about, and its records are marked", async ({ page, server, guard }) => {
  await openCase(page, CASE, "Evidence");
  await page.getByLabel("Evidence file").setInputFiles({
    name: "messages.csv",
    mimeType: "text/csv",
    buffer: readFileSync(path.join(server.samples, "messages.csv")),
  });
  const wizard = page.getByRole("dialog", { name: "Import messages.csv" });
  guard.expect("console error", /status of 409 .*\/ingest\)$/);
  await wizard.getByRole("button", { name: "Start ingestion" }).click();
  await expect(wizard.getByRole("alert")).toContainText("Records will be marked as duplicates.");
  await wizard.getByRole("button", { name: "Import again anyway" }).click();
  await expect(wizard).toHaveCount(0);
  const both = dataset(page, "messages.csv");
  await expect(both).toHaveCount(2);
  await expect(both.first().getByRole("cell", { name: "complete", exact: true })).toBeVisible();
  await expect(both.filter({ has: page.getByRole("cell", { name: "32", exact: true }) })).toHaveCount(2);
  await expect(both.first().getByRole("cell").nth(4)).toHaveText("32");
});
