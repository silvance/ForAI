// The pages that show what is derived from the records, each on the demonstration case.
// The numbers are those of the generated data (samples/synthetic/generate.py) as
// scripts/demo.py imports it. Nothing here changes the case.
import { DEMONSTRATION, goTo, openCase, originalFields, references, row, rows } from "./support/pages.ts";
import { expect, test } from "./support/test.ts";

test("Dashboard: what the open case holds", async ({ page }) => {
  await openCase(page, DEMONSTRATION);
  const main = page.getByRole("main");
  await expect(main).toContainText("Harbor Lane (synthetic)");
  await expect(main).toContainText(/3\s*Evidence items\s*17\s*Datasets\s*146\s*Source records/);
  await expect(main).toContainText("146 of 146 passages embedded");
});

test("Timeline: a record without a usable time is counted and listed, not left out", async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Timeline");
  const timeline = page.getByRole("region", { name: "Timeline", exact: true });
  await expect(timeline).toContainText("The timeline shows 116 timestamp values from 99 records, of 146 records in scope");
  await expect(timeline).toContainText("44 records have no timestamp value at all; 4 timestamp values could not be placed");
  await timeline.getByRole("button", { name: "Not placed (48)" }).click();
  const listed = page.getByRole("grid").getByRole("rowgroup").getByRole("row");
  await expect(listed.filter({ hasText: "14/03/2025 25:61" })).toContainText("ART-26");
  await expect(listed.filter({ hasText: "Call me when you can." })).toContainText("ART-25");
});

test("Timeline: choosing a year narrows the list to it", async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Timeline");
  await page.getByRole("button", { name: "2024: 1 value(s)" }).click();
  await expect(rows(page, "Timeline")).toHaveCount(1);
  await expect(rows(page, "Timeline")).toContainText(/2024-11-20 22:30:00Z.*ART-65.*Mara \(old SIM\)/s);
});

test("Entities: an identifier, how often it is mentioned, and where", async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Entities");
  await page.getByRole("textbox", { name: "Identifier contains" }).fill("lena.okafor@example.org");
  await expect(rows(page, "Identifiers")).toHaveCount(1);
  await expect(rows(page, "Identifiers")).toContainText(/e-mail address\s*lena\.okafor@example\.org\s*3\s*3\s*Pattern/);
  await rows(page, "Identifiers").getByText("lena.okafor@example.org").click();
  await expect(page.getByRole("list", { name: "Mentions" }).getByRole("listitem")).toHaveCount(3);
});

test("Communications: a conversation with its messages, and those that have no time", async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Communications");
  await expect(page.getByRole("region", { name: "Conversations" })).toContainText(
    "41 of 146 record(s) in scope belong to a dataset that is read as communications; 40 of them are in a conversation.",
  );
  await rows(page, "Conversations").filter({ has: page.getByText("side", { exact: true }) }).click();
  const conversation = page.getByRole("region", { name: "Conversation", exact: true });
  const placed = conversation.getByRole("list", { name: "Messages in order of time" }).getByRole("listitem");
  await expect(placed).toHaveCount(14);
  await expect(placed.first()).toContainText("Are we still moving the blue pallets tonight?");
  const without = conversation.getByRole("list", { name: "Messages without a usable time" }).getByRole("listitem");
  await expect(without).toHaveCount(2);
  await expect(without.first()).toContainText("Call me when you can.");
});

test("Triage: records nobody rated are listed as that, and instruction-like text comes first", async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Triage");
  const queue = page.getByRole("region", { name: "Queue" });
  await expect(queue).toContainText("Queue (146)");
  await expect(queue).toContainText("A model has rated 36 of 146 record(s) in scope");
  await expect(queue).toContainText('110 have NOT been rated and are listed as "not assessed", which is not a rating.');
  // ART-28 was rated "low" by the scripted model and stands first all the same.
  await expect(rows(page, "Triage queue").first()).toContainText(/ART-28\s*Low/);
  await expect(rows(page, "Triage queue").nth(1)).toContainText(/ART-41\s*Not assessed/);
  await expect.poll(async () => (await references(page, "Triage queue")).slice(15, 19)).toEqual(["ART-5", "ART-6", "ART-21", "ART-23"]);
});

test("Translation: a translation stands beside its original", async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Translation");
  await page.getByRole("button", { name: /messages\.csv · Body → English/ }).click();
  await page.getByRole("grid").getByText("ART-9", { exact: true }).click();
  await expect(page.getByRole("region", { name: "Original text" })).toContainText("¿Puedes cubrir mi turno el sábado? Tengo que ir a Córdoba.");
  await expect(page.getByRole("region", { name: "Translation of this record" })).toContainText(
    "Can you cover my shift on Saturday? I have to go to Córdoba.",
  );
  await page.getByRole("grid").getByText("ART-13", { exact: true }).click();
  await expect(page.getByRole("region", { name: "Original text" })).toContainText("Свяжись со мной, когда будешь на месте.");
  await expect(page.getByRole("region", { name: "Translation of this record" })).toContainText("[SCRIPTED, NOT A TRANSLATION]");
});

test("Pictures: one is shown when it is asked for, and drawn by the browser", async ({ page, guard }) => {
  await openCase(page, DEMONSTRATION, "Pictures");
  await expect(page.getByRole("region", { name: "Picture records" })).toContainText("9 picture record(s); a model's description exists for 3.");
  const reference = "ART-139";
  await expect(row(page, "Picture records", reference)).toContainText(/Screenshots\/gate\.png\s*PNG 320×120/);
  await row(page, "Picture records", reference).click();
  const record = page.getByRole("region", { name: "Record", exact: true });
  const picture = record.getByRole("img", { name: `Picture of record ${reference}` });
  const ask = record.getByRole("button", { name: "Show picture" });
  await expect(ask).toBeVisible();
  await expect(picture).toHaveCount(0);
  expect(guard.requests.filter((address) => address.endsWith("/file"))).toEqual([]);
  await ask.click();
  await expect(picture).toBeVisible();
  await expect
    .poll(() => picture.evaluate((image) => [(image as HTMLImageElement).naturalWidth, (image as HTMLImageElement).naturalHeight]))
    .toEqual([320, 120]);
});

test("Pictures: a file that is cut short does not stop the page", async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Pictures");
  await row(page, "Picture records", "ART-140").click();
  const record = page.getByRole("region", { name: "Record", exact: true });
  await record.getByRole("button", { name: "Show picture" }).click();
  await expect(record.getByRole("button", { name: "Hide picture" })).toBeVisible();
  expect((await originalFields(record, "ART-140")).file_name).toBe("Screenshots/cut.png");
});

test("Documents: a list of contradictions says of each quotation whether it is there", async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Documents");
  const list = page.getByRole("region", { name: /^List of contradictions from AI run/ });
  await expect(list).toContainText('records 1 to 11 of the 11 record(s) of "statement.docx"; records 1 to 4 of the 4 record(s) of "delivery_note.pdf"');
  const pairs = list.getByRole("listitem");
  await expect(pairs).toHaveCount(3);
  await expect(pairs.nth(0)).toContainText("Both quotations stand in their records");
  await expect(pairs.nth(1)).toContainText("A quotation was not found in its record");
  await expect(pairs.nth(2)).toContainText("Names a record that was not supplied");
  await pairs.nth(0).getByRole("button", { name: "ART-122" }).click();
  const record = await originalFields(page.getByRole("region", { name: "Record", exact: true }), "ART-122");
  expect(record.properties).toContain('"title": "Statement HLXU 4471"');
});

test("every page: opened one after the other, nothing is asked of another machine and every control has a name", async ({ page, guard }) => {
  await openCase(page, DEMONSTRATION);
  const names = ["Dashboard", "Cases", "Evidence", "Search", "Timeline", "Entities", "Communications", "Triage", "Translation",
    "Pictures", "Documents", "AI Analysis", "Notes", "Reports", "Audit Log", "Settings"];
  const links = page.getByRole("navigation", { name: "Main navigation" }).getByRole("link");
  await expect(links).toHaveCount(names.length);
  const nameless: string[] = [];
  for (const name of names) {
    await goTo(page, name);
    await expect(page.getByRole("main").getByRole("heading").or(page.getByRole("main").getByRole("strong")).first()).toBeVisible();
    await page.waitForLoadState("networkidle");
    // A line of the browser's own list of what a page offers: "- button" with no name after it.
    const offered = await page.locator("body").ariaSnapshot();
    expect(offered).toContain("- button");
    for (const line of offered.split("\n")) {
      if (/^\s*- (button|checkbox|combobox|grid|link|radio|searchbox|separator|slider|spinbutton|table|textbox)(:| \[|$)/.test(line)) {
        nameless.push(`${name}: ${line.trim()}`);
      }
    }
  }
  expect(nameless).toEqual([]);
  expect(guard.requests.length).toBeGreaterThan(names.length);
  expect(guard.requests.filter((address) => guard.elsewhere(address))).toEqual([]);
});
