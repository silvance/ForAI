// How the workbench is used: theme, panes, keys, and lists longer than a page can hold.
import type { Locator, Page } from "@playwright/test";

import { DEMONSTRATION, goTo, navigation, openCase, references, row, rows } from "./support/pages.ts";
import { expect, test } from "./support/test.ts";

/** How bright the page is behind everything, from 0 (black) to 255. */
async function brightness(page: Page): Promise<number> {
  return page.evaluate(() => {
    const parts = /rgba?\((\d+), (\d+), (\d+)/.exec(getComputedStyle(document.body).backgroundColor);
    return parts ? (Number(parts[1]) + Number(parts[2]) + Number(parts[3])) / 3 : Number.NaN;
  });
}

test("the theme that was chosen is there after a reload; otherwise the system's is used", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  await goTo(page, "Settings");
  const theme = page.getByRole("group", { name: "Theme" });
  await expect(theme.getByRole("button", { name: "System" })).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => brightness(page)).toBeGreaterThan(200);
  await page.emulateMedia({ colorScheme: "dark" });
  await expect.poll(() => brightness(page)).toBeLessThan(60);

  await theme.getByRole("button", { name: "Light" }).click();
  await expect.poll(() => brightness(page)).toBeGreaterThan(200);
  await page.emulateMedia({ colorScheme: "light" });
  await theme.getByRole("button", { name: "Dark" }).click();
  await expect.poll(() => brightness(page)).toBeLessThan(60);
  await page.reload();
  await expect(theme.getByRole("button", { name: "Dark" })).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => brightness(page)).toBeLessThan(60);
});

async function width(pane: Locator): Promise<number> {
  return Math.round((await pane.boundingBox())?.width ?? Number.NaN);
}

test("the panes are resized with the mouse and the keyboard, and stay as they were left", async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Search");
  const filters = page.getByRole("region", { name: "Filters" });
  const results = page.getByRole("region", { name: "Results", exact: true });
  const record = page.getByRole("region", { name: "Source record" });
  const before = { filters: await width(filters), results: await width(results), record: await width(record) };

  const splitter = page.getByRole("separator", { name: "Resize Filters pane" });
  const box = await splitter.boundingBox();
  if (!box) throw new Error("the splitter is not on the page");
  const y = box.y + 300;
  await page.mouse.move(box.x + box.width / 2, y);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2 + 40, y);
  await page.mouse.move(box.x + box.width / 2 + 90, y);
  await page.mouse.up();
  expect(await width(filters)).toBe(before.filters + 90);
  expect(await width(results)).toBe(before.results - 90);
  // The button is up: moving on changes nothing.
  await page.mouse.move(box.x + 300, y);
  expect(await width(filters)).toBe(before.filters + 90);

  await page.getByRole("separator", { name: "Resize Source record pane" }).focus();
  await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("ArrowLeft");
  await expect.poll(() => width(record)).toBe(before.record + 32);

  await page.reload();
  await expect(filters).toBeVisible();
  expect(await width(filters)).toBe(before.filters + 90);
  expect(await width(record)).toBe(before.record + 32);
});

test("the keys that the navigation shows go to the pages", async ({ page }) => {
  await openCase(page, DEMONSTRATION);
  const links = await navigation(page).getByRole("link").all();
  expect(links).toHaveLength(16);
  // From the last to the first: the first is where the page starts.
  for (const link of links.reverse()) {
    const key = /\bg ([a-z])\s*$/.exec(await link.innerText())?.[1];
    expect(key).toBeTruthy();
    await page.keyboard.press("g");
    await page.keyboard.press(key ?? "");
    await expect(link).toHaveAttribute("aria-current", "page");
  }

  // "/" takes the examiner to the search box; there, keys are text.
  await page.keyboard.press("/");
  const box = page.getByRole("searchbox", { name: "Search query" });
  await expect(box).toBeFocused();
  await page.keyboard.type("gate g d");
  await expect(box).toHaveValue("gate g d");
  await expect(navigation(page).getByRole("link", { name: "Search", exact: true })).toHaveAttribute("aria-current", "page");
  await page.keyboard.press("Escape");
  await page.keyboard.press("?");
  const help = page.getByRole("dialog", { name: "Keyboard shortcuts" });
  await expect(help).toContainText("Go to Timeline");
  await page.keyboard.press("Escape");
  await expect(help).toHaveCount(0);
});

test("the selected row moves with j and k, and the record on show with it", async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Search");
  await row(page, "Records", "ART-3").click();
  const shown = page.getByRole("region", { name: "Source record" }).getByRole("strong").filter({ hasText: /^ART-\d+$/ });
  await expect(shown).toHaveText("ART-3");
  await page.keyboard.press("j");
  await expect(shown).toHaveText("ART-4");
  await expect(row(page, "Records", "ART-4")).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("k");
  await expect(shown).toHaveText("ART-3");
});

test("every press of j moves one row, however quickly they follow each other", async ({ page }) => {
  await openCase(page, DEMONSTRATION, "Search");
  await row(page, "Records", "ART-3").click();
  const shown = page.getByRole("region", { name: "Source record" }).getByRole("strong").filter({ hasText: /^ART-\d+$/ });
  await expect(shown).toHaveText("ART-3");
  // As the keyboard sends them while the key is held down and the page is busy.
  await Promise.all(Array.from({ length: 10 }, () => page.keyboard.press("j")));
  await expect(shown).toHaveText("ART-13", { timeout: 15_000 });
});

test("a long list holds few rows at a time and scrolls to later records", async ({ page, workbench }) => {
  const mine = await workbench.newCase("Long list");
  const lines = ["Id,Text"];
  for (let n = 1; n <= 3000; n += 1) lines.push(`L-${n},Line ${n} of the list`);
  await workbench.importFile(mine, "long.csv", Buffer.from(lines.join("\n"), "utf-8"));
  await openCase(page, mine.label, "Search");
  await expect(page.getByRole("region", { name: "Results", exact: true })).toContainText("3,000 record(s) match the current filters");
  await expect(rows(page, "Records").first()).toContainText("ART-1");

  const last = async () => Number(((await references(page, "Records")).at(-1) ?? "").replace("ART-", ""));
  await rows(page, "Records").first().hover();
  let reached = await last();
  for (const goal of [500, 1000, 1500]) {
    await expect
      .poll(async () => {
        await page.mouse.wheel(0, 4000);
        reached = await last();
        return reached;
      })
      .toBeGreaterThan(goal);
    // (What is on the screen, and a dozen rows on either side.)
    expect(await rows(page, "Records").count()).toBeLessThan(90);
  }
  // The list has come to rest when it reads the same twice.
  let listed: string[] = [];
  await expect
    .poll(async () => {
      const before = listed.join();
      listed = await references(page, "Records");
      return listed.join() === before;
    })
    .toBe(true);
  expect(listed).toEqual(listed.map((_, at) => `ART-${Number(listed[0].slice(4)) + at}`));
  const visible = listed[Math.floor(listed.length / 2)];
  await expect(row(page, "Records", visible)).toContainText(`Line ${visible.slice(4)} of the list`);
  await row(page, "Records", visible).click();
  await expect(page.getByRole("region", { name: "Source record" }).getByLabel("Original record fields")).toContainText(
    `Line ${visible.slice(4)} of the list`,
  );
});
