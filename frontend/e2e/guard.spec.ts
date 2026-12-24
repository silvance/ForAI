// The guard that every other test relies on notices what it is there to notice.
import { expect, test } from "./support/test.ts";

test("a request to another address is seen and does not succeed", async ({ page, guard }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  expect(guard.seen).toEqual([]);

  // The page's policy stops these before anything is sent ...
  const failed = await page.evaluate(() => fetch("http://192.0.2.1/seen").then(() => "answered", () => "refused"));
  expect(failed).toBe("refused");
  guard.expect("policy violation", /^connect-src blocked http:\/\/192\.0\.2\.1\/seen/);
  await page.evaluate(() => {
    const picture = new Image();
    picture.src = "http://192.0.2.1/seen.gif";
  });
  guard.expect("policy violation", /^img-src blocked http:\/\/192\.0\.2\.1\/seen\.gif/);
  // (for a picture the browser also reports the request it did not send)
  guard.expect("request elsewhere", /^http:\/\/192\.0\.2\.1\/seen\.gif$/);
  await expect.poll(() => guard.seen.map((one) => one.what).sort()).toEqual(["policy violation", "policy violation", "request elsewhere"]);

  // ... but the policy does not cover a link that is followed.
  guard.expect("request elsewhere", /^http:\/\/192\.0\.2\.1\/followed$/);
  await page.evaluate(() => void window.open("http://192.0.2.1/followed", "_blank", "noopener"));
  await expect.poll(() => guard.seen.map((one) => one.text)).toContain("http://192.0.2.1/followed");
});

test("errors, failures and dialogs are seen", async ({ page, guard }) => {
  await page.goto("/");
  guard.expect("console error", /written by a test/);
  guard.expect("page error", /thrown by a test/);
  guard.expect("dialog", /^alert: opened by a test$/);
  guard.expect("console error", /404 .*\/api\/no-such-thing/);
  await page.evaluate(async () => {
    console.error("written by a test");
    window.setTimeout(() => {
      throw new Error("thrown by a test");
    }, 0);
    alert("opened by a test");
    await fetch("/api/no-such-thing");
  });
  await expect.poll(() => guard.seen.length).toBe(4);
});
