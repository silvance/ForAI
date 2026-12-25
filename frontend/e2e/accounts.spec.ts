// Several examiners: accounts switched on, over HTTPS with the certificate the repository
// has for tests. One story on one server, in order: each step needs the accounts that the
// one before it made. (What the server refuses is tested in backend/tests/test_accounts*.)
import type { Page } from "@playwright/test";

import { goTo } from "./support/pages.ts";
import { expect, test } from "./support/test.ts";

test.use({ serverKind: "accounts", ignoreHTTPSErrors: true });
test.describe.configure({ mode: "serial" });

const ADMINISTRATOR = { name: "ada", password: "harbour lights at seven" };
const GIVEN = "set by the administrator";
const EXAMINER = { name: "ben", password: "a sentence of my own" };

/** What the browser writes on its console when Settings asks for models and none answers. */
const NO_MODEL_SERVER = /status of 503 .*\/api\/inference\/models\)$/;

async function signIn(page: Page, name: string, password: string): Promise<void> {
  const form = page.getByRole("form", { name: "Sign in" });
  await form.getByRole("textbox", { name: "Sign-in name" }).fill(name);
  await form.getByLabel("Password").fill(password);
  await form.getByRole("button", { name: "Sign in" }).click();
}

test("the first account is made on the page, and the session is a cookie no script can read", async ({ page, context, guard }) => {
  await page.goto("/");
  const form = page.getByRole("form", { name: "First account" });
  await form.getByRole("textbox", { name: "Sign-in name" }).fill(ADMINISTRATOR.name);
  await form.getByRole("textbox", { name: "Examiner name" }).fill("Ada Browser");
  await form.getByRole("textbox", { name: "Examiner ID / badge" }).fill("E2E-1");
  await form.getByLabel("New password").fill(ADMINISTRATOR.password);
  await form.getByLabel("The same once more").fill("something else entirely");
  const make = form.getByRole("button", { name: "Make the account and sign in" });
  await expect(form).toContainText("The two are not the same.");
  await expect(make).toBeDisabled();
  await form.getByLabel("The same once more").fill(ADMINISTRATOR.password);
  await make.click();
  await expect(page.getByRole("banner")).toContainText("Ada Browser (E2E-1)");

  const cookies = await context.cookies();
  expect(cookies).toHaveLength(1);
  expect(cookies[0]).toMatchObject({
    name: "__Host-forai_session",
    httpOnly: true,
    secure: true,
    sameSite: "Strict",
    path: "/",
    domain: "127.0.0.1",
  });
  expect(await page.evaluate(() => document.cookie)).toBe("");

  // The administrator makes a case and the account of a second examiner.
  await goTo(page, "Cases");
  await page.getByRole("button", { name: "New case" }).click();
  await page.getByRole("textbox", { name: "Case number" }).fill("SHARED-1");
  await page.getByRole("textbox", { name: "Case name" }).fill("Shared");
  await page.getByRole("button", { name: "Create case" }).click();
  await expect(page.getByLabel("Case", { exact: true })).toContainText("SHARED-1 — Shared");
  guard.expect("console error", NO_MODEL_SERVER);
  await goTo(page, "Settings");
  await expect(page.getByRole("main")).toContainText("The model list could not be loaded");
  const account = page.getByRole("form", { name: "New account" });
  await account.getByRole("textbox", { name: "Sign-in name" }).fill(EXAMINER.name);
  await account.getByRole("textbox", { name: "Examiner name" }).fill("Ben Browser");
  await account.getByRole("textbox", { name: "Examiner ID / badge" }).fill("E2E-2");
  await account.getByLabel("New password").fill(GIVEN);
  await account.getByLabel("The same once more").fill(GIVEN);
  await account.getByRole("button", { name: "Make the account" }).click();
  await expect(page.getByRole("table", { name: "Accounts" }).getByRole("row").filter({ hasText: "Ben Browser" })).toContainText(
    "password to be replaced",
  );
});

test("the second examiner replaces the password first, and is not offered what an administrator does", async ({ page, guard }) => {
  await page.goto("/");
  guard.expect("console error", /status of 401 .*\/api\/session\)$/);
  await signIn(page, EXAMINER.name, "not the password");
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.getByRole("navigation")).toHaveCount(0);

  await signIn(page, EXAMINER.name, GIVEN);
  const choose = page.getByRole("form", { name: "Choose a password" });
  await expect(choose).toBeVisible();
  await expect(page.getByRole("navigation")).toHaveCount(0);
  // Not a way round it: the pages are not there under their addresses either.
  await page.goto("/#/cases");
  await page.reload();
  await expect(choose).toBeVisible();
  await choose.getByLabel("The password you were given").fill(GIVEN);
  await choose.getByLabel("New password").fill(EXAMINER.password);
  await choose.getByLabel("The same once more").fill(EXAMINER.password);
  await choose.getByRole("button", { name: "Save the password" }).click();
  await expect(page.getByRole("banner")).toContainText("Ben Browser (E2E-2)");

  await goTo(page, "Cases");
  const listed = page.getByRole("table", { name: "Cases" }).getByRole("row").filter({ hasText: "SHARED-1" });
  await expect(listed.getByRole("button", { name: "Export" })).toBeEnabled();
  await expect(listed.getByRole("button", { name: "Delete…" })).toBeDisabled();
  guard.expect("console error", NO_MODEL_SERVER);
  await goTo(page, "Settings");
  const main = page.getByRole("main");
  await expect(main).toContainText("Only an administrator changes the model settings.");
  await expect(main).toContainText("The model list could not be loaded");
  await expect(page.getByRole("button", { name: "Save inference settings" })).toBeDisabled();
  await expect(page.getByRole("form", { name: "Change password" })).toBeVisible();
  await expect(page.getByRole("table", { name: "Accounts" })).toHaveCount(0);
  await expect(page.getByRole("form", { name: "New account" })).toHaveCount(0);
});

test("signing out takes everything off the page and ends the session", async ({ page, context }) => {
  await page.goto("/");
  await signIn(page, EXAMINER.name, EXAMINER.password);
  await goTo(page, "Cases");
  const [session] = await context.cookies();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("form", { name: "Sign in" })).toBeVisible();
  await expect(page.getByRole("banner")).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText("SHARED-1");
  expect(await context.cookies()).toEqual([]);
  // The browser's back button brings nothing back, and neither does the old cookie.
  await page.goBack();
  await expect(page.locator("body")).not.toContainText("SHARED-1");
  await context.addCookies([session]);
  await page.goto("/");
  await expect(page.getByRole("form", { name: "Sign in" })).toBeVisible();
});

test("an administrator changes the name and the organization of an account, and the log says so", async ({ page, guard }) => {
  await page.goto("/");
  await signIn(page, ADMINISTRATOR.name, ADMINISTRATOR.password);
  guard.expect("console error", NO_MODEL_SERVER);
  await goTo(page, "Settings");
  await expect(page.getByRole("main")).toContainText("The model list could not be loaded");
  const accounts = page.getByRole("table", { name: "Accounts" });
  const log = page.getByRole("table", { name: "Workbench log" });
  await expect(log).toContainText("account.created");
  await expect(log).not.toContainText("account.changed");

  await accounts.getByRole("row").filter({ hasText: "E2E-2" }).getByRole("button", { name: "Change name or organization…" }).click();
  const form = page.getByRole("form", { name: `Name and organization of ${EXAMINER.name}` });
  await form.getByRole("textbox", { name: "Examiner name" }).fill("Ben Newname");
  await form.getByRole("textbox", { name: "Organization" }).fill("Second Lab");
  await form.getByRole("button", { name: "Save for ben" }).click();
  await expect(page.getByText("ben: the name is now “Ben Newname” and the organization is now “Second Lab”.")).toBeVisible();
  await expect(accounts.getByRole("row").filter({ hasText: "E2E-2" })).toContainText(/Ben Newname.*Second Lab/s);
  await expect(log).toContainText("account.changed");

  // One's own name: at the top of the page and under Your account at once.
  const own = accounts.getByRole("row").filter({ has: page.getByRole("cell", { name: ADMINISTRATOR.name, exact: true }) });
  await own.getByRole("button", { name: "Change name or organization…" }).click();
  await page.getByRole("form", { name: `Name and organization of ${ADMINISTRATOR.name}` }).getByRole("textbox", { name: "Examiner name" }).fill("Ada Newname");
  await page.getByRole("button", { name: "Save for ada" }).click();
  await expect(page.getByRole("banner")).toContainText("Ada Newname (E2E-1)");
  await expect(page.getByRole("main").locator("section").first()).toContainText("Ada Newname");
});
