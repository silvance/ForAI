// What every browser test stands on: a server, and a guard that watches the browser.
import { expect, test as base, type BrowserContext } from "@playwright/test";

import { SEEDED } from "./global-setup.ts";
import { startServer, type Server, type ServerKind } from "./server.ts";
import { Workbench } from "./workbench.ts";

export { expect };

export type Noticed = "request elsewhere" | "console error" | "page error" | "policy violation" | "dialog";

/** Whatever the browser did that no page of the workbench may do. A test fails for each
 *  one it did not expect, and for each one it expected that did not happen. */
export class Guard {
  readonly seen: { what: Noticed; text: string }[] = [];
  readonly requests: string[] = [];
  private readonly expected: { what: Noticed; text: RegExp; times: number }[] = [];
  private readonly origin: string;

  constructor(url: string) {
    this.origin = new URL(url).origin;
  }

  /** This exact thing is going to happen, this many times. */
  expect(what: Noticed, text: RegExp, times = 1): void {
    this.expected.push({ what, text, times });
  }

  elsewhere(address: string): boolean {
    const url = new URL(address);
    // Made by the page itself and fetched from nowhere.
    if (url.protocol === "data:" || address === "about:blank") return false;
    const origin = url.protocol === "ws:" || url.protocol === "wss:" ? `${url.protocol.replace("ws", "http")}//${url.host}` : url.origin;
    return origin !== this.origin;
  }

  async watch(context: BrowserContext): Promise<void> {
    const note = (what: Noticed, text: string) => this.seen.push({ what, text });
    const request = (address: string) => {
      this.requests.push(address);
      if (this.elsewhere(address)) note("request elsewhere", address);
    };
    context.on("request", (made) => request(made.url()));
    context.on("page", (page) => page.on("websocket", (socket) => request(socket.url())));
    context.on("weberror", (error) => note("page error", String(error.error().stack ?? error.error())));
    context.on("dialog", (dialog) => {
      note("dialog", `${dialog.type()}: ${dialog.message()}`);
      void dialog.dismiss();
    });
    context.on("console", (message) => {
      if (message.type() !== "error") return;
      const text = message.text();
      if (text.startsWith(POLICY)) note("policy violation", text.slice(POLICY.length));
      // The browser reports a violation on the console as well; it is counted once.
      else if (!/Content Security Policy/i.test(text)) note("console error", `${text} (${message.location().url})`);
    });
    await context.addInitScript((prefix) => {
      document.addEventListener("securitypolicyviolation", (event) =>
        console.error(`${prefix}${event.effectiveDirective} blocked ${event.blockedURI}`),
      );
    }, POLICY);
  }

  check(): void {
    const left = [...this.seen];
    const missing: string[] = [];
    for (const { what, text, times } of this.expected) {
      for (let n = 0; n < times; n += 1) {
        const at = left.findIndex((one) => one.what === what && text.test(one.text));
        if (at === -1) missing.push(`${what} ${text}`);
        else left.splice(at, 1);
      }
    }
    expect(left, "what the browser did that no page of the workbench may do").toEqual([]);
    expect(missing, "what this test said would happen and did not").toEqual([]);
  }
}

const POLICY = "[content security policy] ";

export const test = base.extend<
  { guard: Guard; workbench: Workbench },
  { serverKind: ServerKind; server: Server }
>({
  // `test.use({ serverKind: "empty" })` at the top of a file gives that file a server of
  // its own: its tests change what they find, and nobody else sees it.
  serverKind: ["seeded", { option: true, scope: "worker" }],
  server: [
    async ({ serverKind }, use) => {
      const seeded = process.env[SEEDED];
      if (serverKind === "seeded" && seeded) {
        await use(JSON.parse(seeded) as Server);
        return;
      }
      const running = await startServer(serverKind);
      await use(running.server);
      await running.stop();
    },
    { scope: "worker", timeout: 300_000 },
  ],
  baseURL: async ({ server }, use) => use(server.url),
  guard: [
    async ({ context, server }, use) => {
      const guard = new Guard(server.url);
      await guard.watch(context);
      await use(guard);
      guard.check();
    },
    { auto: true },
  ],
  workbench: async ({ playwright, server }, use) => {
    const request = await playwright.request.newContext({
      baseURL: server.url,
      extraHTTPHeaders: { "X-ForAI-Request": "1" },
    });
    await use(new Workbench(request));
    await request.dispose();
  },
});
