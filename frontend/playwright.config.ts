// The browser tests: the real server, the built user interface, a scripted model and
// synthetic data. `npm run build` comes first; e2e/support/server.ts starts the servers.
// Playwright and its browser are test tools: nothing of them is in the built interface.
import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  outputDir: "./test-results",
  globalSetup: "./e2e/support/global-setup.ts",
  // One server process and one data directory, used by one test at a time.
  workers: 1,
  fullyParallel: false,
  // A test that passes the second time has shown something, and it must not be hidden.
  retries: 0,
  forbidOnly: Boolean(process.env.CI),
  // Generous, because the hosted Windows machine is several times slower than Linux, and
  // finite, so that something that hangs names itself.
  timeout: 180_000,
  expect: { timeout: 45_000 },
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    browserName: "chromium",
    // The browser itself without a window, not the reduced build made for tests.
    channel: "chromium",
    viewport: { width: 1600, height: 1000 },
    // Not UTC, so that a time shown in the machine's zone under the heading "UTC" is seen.
    timezoneId: "America/New_York",
    locale: "en-US",
    actionTimeout: 45_000,
    navigationTimeout: 60_000,
    screenshot: "only-on-failure",
    trace: "off",
    video: "off",
    launchOptions: {
      // The tests count every request to another address. This makes sure that one which is
      // tried, by a mistake in the application, does not leave the machine either.
      args: ["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"],
    },
  },
});
