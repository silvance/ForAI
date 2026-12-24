// Finding things on the pages as an examiner does: by what they are called.
import { expect, type Locator, type Page } from "@playwright/test";

export const DEMONSTRATION = "SYN-2025-001 — Harbor Lane (synthetic)";

/** Open the workbench, choose a case at the top of the page and go to one of its pages. */
export async function openCase(page: Page, label: string, to?: string): Promise<void> {
  await page.goto("/");
  await page.getByLabel("Case", { exact: true }).selectOption({ label });
  await expect(page.getByRole("banner")).toContainText("audit head");
  if (to) await goTo(page, to);
}

export function navigation(page: Page): Locator {
  return page.getByRole("navigation", { name: "Main navigation" });
}

export async function goTo(page: Page, name: string): Promise<void> {
  const link = navigation(page).getByRole("link", { name, exact: true });
  await link.click();
  await expect(link).toHaveAttribute("aria-current", "page");
}

/** The rows of a table that hold records, without the row of its headings. */
export function rows(page: Page, table: string): Locator {
  return page.getByRole("grid", { name: table, exact: true }).getByRole("rowgroup").getByRole("row");
}

export function row(page: Page, table: string, reference: string): Locator {
  return rows(page, table).filter({ has: page.getByText(reference, { exact: true }) });
}

/** The record numbers a table shows, in its order. */
export async function references(page: Page, table: string): Promise<string[]> {
  return (await rows(page, table).allInnerTexts()).map((text) => /ART-\d+/.exec(text)?.[0] ?? text);
}

export async function search(page: Page, mode: string, query: string): Promise<void> {
  const bar = page.getByRole("search");
  await bar.getByLabel("Search mode").selectOption({ label: mode });
  await bar.getByRole("searchbox", { name: "Search query" }).fill(query);
  await bar.getByRole("button", { name: "Search" }).click();
}

/** The fields of a record as the viewer in this part of the page lists them. */
export async function originalFields(within: Locator, reference: string): Promise<Record<string, string>> {
  await expect(within.getByRole("strong").filter({ hasText: new RegExp(`^${reference}$`) })).toBeVisible();
  const list = within.getByLabel("Original record fields");
  await expect(list).toBeVisible();
  const cells = await list.locator(":scope > *").allInnerTexts();
  const out: Record<string, string> = {};
  for (let at = 0; at + 1 < cells.length; at += 2) out[cells[at]] = cells[at + 1];
  return out;
}

/** The characters that change what is read without being seen (lib/unseen.ts), written
 *  here a second time so that a test does not rest on the code it tests. */
export const UNSEEN = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u{e0000}-\u{e007f}]/u;

/** Everything the page would show or read out: its text, and the texts of its tooltips. */
export async function allText(page: Page): Promise<string> {
  return page.evaluate(() => {
    const spoken = [...document.querySelectorAll("*")].flatMap((element) =>
      ["title", "aria-label", "alt", "placeholder"].map((name) => element.getAttribute(name) ?? ""),
    );
    return [document.body.textContent ?? "", ...spoken].join("\n");
  });
}

/** Elements that markup inside a record would have made. The pages use none of these. */
export async function foreignElements(page: Page): Promise<string[]> {
  return page.evaluate(() =>
    [...document.querySelectorAll("img, iframe, object, embed, video, audio, script:not([src]), a[href^='http'], a[href^='javascript'], [onerror], [onload], [onclick]")].map(
      (element) => element.outerHTML.slice(0, 200),
    ),
  );
}
