// What the guides need a browser for. Started by build.py; Playwright and its Chromium are
// the ones of the browser tests (frontend/package.json).
//
//     node guides/browser.cjs shots http://127.0.0.1:PORT FOLDER [a made-up file to choose for an import]
//         the pictures: every page of the demonstration (scripts/demo.py: made-up data, a
//         scripted stand-in for a model), as a browser shows it
//     node guides/browser.cjs pdf FILE.html FILE.pdf
//         a page printed as the PDF file, at the paper size its style sheet names
const { chromium } = require("playwright");

const [what, ...given] = process.argv.slice(2);
const [base, out, file] = given;
const CASE = "SYN-2025-001 — Harbor Lane (synthetic)";
const failed = [];

async function shots() {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1180, height: 760 }, deviceScaleFactor: 1.5 });
  page.setDefaultTimeout(15000);
  const nav = page.getByRole("navigation", { name: "Main navigation" });

  const open = async (name) => {
    const link = nav.getByRole("link", { name, exact: true });
    await link.click();
    await page.waitForLoadState("networkidle");
  };
  const settle = async () => {
    await page.waitForLoadState("networkidle");
    await page.waitForTimeout(400);
  };
  const shot = async (name, clip) => {
    await settle();
    // A page that is longer than the window moves as a whole when a row far down is chosen.
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: `${out}/${name}.png`, ...(clip ? { clip } : {}) });
  };
  // One picture: a step that fails is named at the end and the build fails, so that a page
  // that changed is not shown as it was.
  const picture = async (name, pageName, steps, clip) => {
    try {
      await open(pageName);
      if (steps) await steps();
      await shot(name, clip);
    } catch (error) {
      failed.push(`${name}: ${String(error).split("\n")[0].slice(0, 300)}`);
    }
  };

  await page.goto(base + "/");
  await page.getByLabel("Case", { exact: true }).selectOption({ label: CASE });
  await page.getByRole("banner").getByText("audit head").waitFor();

  // Above the workstation's own values (folder, disk), which are this machine's.
  await picture("dashboard", "Dashboard", null, { x: 0, y: 0, width: 1180, height: 470 });
  await picture("cases", "Cases", null, { x: 0, y: 0, width: 1180, height: 300 });
  await picture("evidence", "Evidence");
  await picture("search", "Search", async () => {
    const bar = page.getByRole("search");
    await bar.getByLabel("Search mode").selectOption({ label: "Full-text" });
    await bar.getByRole("searchbox", { name: "Search query" }).fill("pallets");
    await bar.getByRole("button", { name: "Search" }).click();
    await settle();
    await page.getByRole("region", { name: "Results", exact: true }).getByText(/^ART-\d+$/).first().click();
    await page.getByLabel("Original record fields").waitFor();
  });
  await picture("timeline", "Timeline", async () => {
    await page.getByText(/^2025-03-14 12:00:00Z/).first().click();
    await page.getByLabel("Original record fields").waitFor();
  });
  await picture("entities", "Entities", async () => {
    await page.getByText("mara.voss@example.com", { exact: true }).first().click();
  });
  await picture("communications", "Communications", async () => {
    await page.getByText("ops", { exact: true }).first().click();
  });
  await picture("triage", "Triage", async () => {
    await page.getByText("ART-28", { exact: true }).first().click();
  });
  await picture("translation", "Translation", async () => {
    await page.getByRole("button", { name: /messages\.csv · Body → English/ }).click();
    await settle();
    await page.getByRole("row").filter({ hasText: "By a model, not reviewed" }).first().click();
  });
  await picture("pictures", "Pictures", async () => {
    await page.getByText("ART-133", { exact: true }).first().click();
  });
  await picture("documents", "Documents");
  await picture("analysis", "AI Analysis", async () => {
    await page.getByLabel("Retrieval", { exact: true }).selectOption({ label: "Full-text only" });
    await page.getByRole("textbox", { name: "Question about the evidence" }).fill("Which pallets were moved?");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    const answer = page.getByRole("article", { name: /^AI run \d+$/ });
    await answer.waitFor({ timeout: 60000 });
    await answer.getByRole("button", { name: /^Source S\d+: show the cited record$/ }).first().click();
  });
  await picture("notes", "Notes", async () => {
    await page.getByText("The gate code was reused").first().click();
  });
  await picture("reports", "Reports", async () => {
    await page.getByText("Demonstration report (synthetic data)").first().click();
  });
  await picture("audit", "Audit Log", async () => {
    await page.getByRole("button", { name: "Verify log and records" }).click();
    await settle();
    await page.getByText("#140", { exact: true }).first().click();
  });
  await picture("settings", "Settings");
  await picture("settings-models", "Settings", async () => {
    await page.getByText("Which model for which work").click();
    await page.getByText("Which model for which work").scrollIntoViewIfNeeded();
  });
  // The table of the policy down to the row before the data directory, which is a folder
  // of the machine the guide was built on.
  try {
    await open("Settings");
    const heading = page.getByRole("heading", { name: "Workstation policy (read-only)" });
    await heading.scrollIntoViewIfNeeded();
    await settle();
    const from = await heading.boundingBox();
    const to = await page.getByText("Data directory", { exact: true }).boundingBox();
    await page.screenshot({
      path: `${out}/settings-policy.png`,
      clip: { x: 190, y: from.y - 12, width: 990, height: to.y - from.y + 6 },
    });
  } catch (error) {
    failed.push(`settings-policy: ${String(error).split("\n")[0].slice(0, 300)}`);
  }
  // Last, because it adds a file to the case: the steps of an import, up to the one before
  // anything is stored.
  if (file) {
    await picture("import", "Evidence", async () => {
      await page.locator('input[type="file"]').setInputFiles(file);
      await page.getByText(/mapping|Field mapping|Preview/i).first().waitFor();
    });
  }
  await browser.close();
  if (failed.length) {
    console.error("These pictures were not taken:\n  " + failed.join("\n  "));
    process.exit(1);
  }
}

async function pdf() {
  const [html, path] = given;
  const browser = await chromium.launch();
  const page = await browser.newPage();
  await page.goto("file://" + html);
  await page.evaluate(() => document.fonts.ready);
  await page.pdf({ path, preferCSSPageSize: true, printBackground: true, outline: true, tagged: true });
  await browser.close();
}

const run = { shots, pdf }[what];
if (!run) {
  console.error("browser.cjs shots ADDRESS FOLDER [FILE] | browser.cjs pdf FILE.html FILE.pdf");
  process.exit(2);
}
run().catch((error) => {
  console.error(String(error).slice(0, 900));
  process.exit(1);
});
