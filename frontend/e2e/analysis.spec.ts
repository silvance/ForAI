// AI Analysis with the scripted model: what is asked, what comes back, and what the
// examiner makes of it.
import { readFileSync } from "node:fs";
import path from "node:path";

import type { Locator, Page } from "@playwright/test";

import { goTo, openCase, originalFields } from "./support/pages.ts";
import { expect, test } from "./support/test.ts";
import { MESSAGES, type Case } from "./support/workbench.ts";

interface Run {
  id: number;
  status: string;
  response_text: string;
  sources: { label: string; ref: string; passage_text: string }[];
  review: { status: string; note: string; reviewer_name: string };
}

let opened: Case;

test.beforeEach(async ({ page, server, workbench }) => {
  opened = await workbench.newCase("Questions");
  await workbench.importFile(opened, "messages.csv", readFileSync(path.join(server.samples, "messages.csv")), MESSAGES);
  await openCase(page, opened.label, "AI Analysis");
});

async function ask(page: Page, question: string): Promise<void> {
  await page.getByLabel("Retrieval", { exact: true }).selectOption({ label: "Full-text only" });
  await page.getByRole("textbox", { name: "Question about the evidence" }).fill(question);
  await page.getByRole("button", { name: "Ask", exact: true }).click();
}

function finished(page: Page): Locator {
  return page.getByRole("article", { name: /^AI run \d+$/ });
}

test("an answer is shown with its sources, and a reference opens the record it cites", async ({ page, workbench }) => {
  await ask(page, "Who asked for the gate code?");
  const answer = finished(page);
  await expect(answer).toContainText("The supplied record describes the matter [S1].");
  await expect(answer).toContainText("AI-generated — requires examiner review");
  await expect(answer).toContainText(/Retrieval coverage: .*\b32\b/);
  // What the scripted model invents is marked, and is no reference to click on.
  await expect(answer.getByRole("note", { name: "Invalid reference S99: no such source was given to the model" })).toBeVisible();
  await expect(answer).toContainText("4 statements: 2 with valid references, 2 unsupported");

  const { runs } = await workbench.get<{ runs: { id: number }[] }>(`/api/cases/${opened.uuid}/ai-runs`);
  expect(runs).toHaveLength(1);
  const run = await workbench.get<Run>(`/api/cases/${opened.uuid}/ai-runs/${runs[0].id}`);
  expect(run.sources.map((source) => source.label)).toEqual(run.sources.map((_, at) => `S${at + 1}`));

  // The labels on the page are the ones the server gave out, each with its record.
  const sources = page.getByRole("region", { name: "Sources" });
  const listed = sources.getByRole("list", { name: "Sources of the selected run" }).getByRole("listitem");
  await expect(listed).toHaveCount(run.sources.length);
  for (const [at, source] of run.sources.entries()) {
    await expect(listed.nth(at)).toContainText(new RegExp(`^${source.label}${source.ref}\\D`));
  }

  await answer.getByRole("button", { name: "Source S2: show the cited record" }).click();
  await expect(sources.getByRole("heading", { name: "Exact passage given to the model as S2" })).toBeVisible();
  await expect(sources).toContainText(run.sources[1].passage_text.split("\n")[0]);
  const shown = await originalFields(sources, run.sources[1].ref);
  expect(run.sources[1].passage_text).toContain(`Body: ${shown.Body}`);
});

test("the examiner's decision on an answer is recorded and shown", async ({ page, workbench }) => {
  await ask(page, "Which pallets were moved?");
  const answer = finished(page);
  await answer.getByRole("textbox", { name: "Review note" }).fill("Read against ART-21.");
  await answer.getByRole("button", { name: "Confirm" }).click();
  await expect(answer).toContainText("Examiner-confirmed");
  await expect(answer).toContainText("Review: confirmed by Demo Examiner (DEMO-1)");
  await expect(answer).toContainText("“Read against ART-21.”");
  await expect(answer).not.toContainText("requires examiner review");

  await answer.getByRole("textbox", { name: "Review note" }).fill("The count is another one.");
  await answer.getByRole("button", { name: "Reject" }).click();
  await expect(answer).toContainText("AI-generated — rejected by examiner");
  await expect(answer).not.toContainText("Examiner-confirmed");

  const id = Number(/\d+/.exec((await answer.getAttribute("aria-label")) ?? "")?.[0]);
  const run = await workbench.get<Run>(`/api/cases/${opened.uuid}/ai-runs/${id}`);
  expect(run.review).toMatchObject({ status: "rejected", note: "The count is another one.", reviewer_name: "Demo Examiner" });

  // And it is still there for whoever opens the conversation again.
  await page.reload();
  await page.getByRole("button", { name: /Which pallets were moved\?.*1 run/ }).click();
  await expect(finished(page)).toContainText("AI-generated — rejected by examiner");
});

test("an answer arrives word by word and can be stopped", async ({ page, workbench }) => {
  await ask(page, "Answer at length: what is known about the pallets?");
  const running = page.getByRole("article", { name: "AI run in progress" });
  // Some of it is there while the rest is still to come ...
  await expect(running).toContainText(/\bword5\b/);
  await expect(running).toContainText("Streaming, not yet validated.");
  await expect(running).not.toContainText("word3000");
  // ... and more of it later.
  await expect(running).toContainText(/\bword40\b/);

  await running.getByRole("button", { name: "Stop" }).click();
  const answer = finished(page);
  await expect(answer).toContainText("This answer is incomplete: generation was stopped by the examiner.");
  await expect(answer).toContainText(/\bword40\b/);
  await expect(answer).not.toContainText("word3000");
  await expect(running).toHaveCount(0);

  const { runs } = await workbench.get<{ runs: { id: number; status: string }[] }>(`/api/cases/${opened.uuid}/ai-runs`);
  expect(runs.map((run) => run.status)).toEqual(["cancelled"]);

  // The next question can be asked at once.
  await ask(page, "Who asked for the gate code?");
  await expect(finished(page).last()).toContainText("The supplied record describes the matter");
});

test("a pinned record is given to the model whatever the search finds", async ({ page }) => {
  await goTo(page, "Search");
  await page.getByRole("grid", { name: "Records" }).getByText("ART-24", { exact: true }).click();
  await page.getByRole("button", { name: "Pin for AI question" }).click();
  await expect(page.getByRole("button", { name: "Pinned for AI question" })).toHaveAttribute("aria-pressed", "true");
  await page.reload();
  await goTo(page, "AI Analysis");
  const scope = page.getByRole("region", { name: "Scope and conversations" });
  await expect(scope).toContainText("Pinned records (1)");
  await expect(scope.getByRole("link", { name: "ART-24" })).toBeVisible();

  await page.getByLabel("Retrieval", { exact: true }).selectOption({ label: "Full-text only" });
  await page.getByRole("textbox", { name: "Question about the evidence" }).fill("zeppelin");
  await page.keyboard.press("Enter");
  await expect(finished(page)).toContainText("The supplied record describes the matter [S1].");
  const listed = page.getByRole("list", { name: "Sources of the selected run" }).getByRole("listitem");
  await expect(listed).toHaveCount(1);
  await expect(listed).toContainText("ART-24");
  await expect(listed).toContainText("pinned");
});
