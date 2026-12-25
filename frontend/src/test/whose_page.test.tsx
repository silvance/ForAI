// Whose page it is, and whether anybody is using it: the real application, with accounts
// on and one server that both a former and a later examiner of this browser speak to.

import { act, cleanup, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { ApiError, get, onTimer, post, setAccount, uploadRaw } from "../api/client";
import { streamChat } from "../api/sse";
import { readOwned, writeOwned } from "../lib/storage";
import { AppProvider, useApp } from "../state/app";
import { SessionGate } from "../state/session";

const CASE = "11111111-1111-1111-1111-111111111111";
const OTHER_CASE = "22222222-2222-2222-2222-222222222222";
const ADA = { id: 1, username: "ada", examiner_name: "Ada Admin", examiner_id: "EX-ADA", organization: "", role: "administrator" };
const BEN = { id: 2, username: "ben", examiner_name: "Ben Examiner", examiner_id: "EX-BEN", organization: "", role: "examiner" };
type Account = typeof ADA;

interface Call {
  at: number;
  key: string;
  headers: Record<string, string>;
}

let signedIn: Account | null;
let accountsOn: boolean;
let job: { kind: string; current: number } | null;
let calls: Call[];

function answer(status: number, body: unknown): Response {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (accountsOn && signedIn) headers["X-ForAI-Account"] = String(signedIn.id);
  return new Response(JSON.stringify(body), { status, headers });
}

function caseInfo(uuid: string) {
  return {
    case_uuid: uuid, case_number: uuid === CASE ? "C-1" : "C-2", name: "Synthetic", description: "", examiner_name: "", examiner_id: "",
    organization: "", status: "open", created_at: "", updated_at: "", created_with: "",
    counts: { evidence_items: 0, datasets: 0, artifacts: 0, ai_runs: 0 }, audit_head: { seq: 1, hash: "00" },
  };
}

function reply(key: string): Response {
  const path = key.split(" ")[1];
  if (path === "/api/session") {
    return answer(200, {
      accounts: accountsOn, signed_in: signedIn !== null, account: signedIn, must_change_password: false,
      first_account: false, encrypted: true, idle_minutes: 30,
    });
  }
  if (accountsOn && !signedIn) return answer(401, { error: { code: "sign_in_required", message: "sign in first" } });
  if (path === "/api/status") {
    return answer(200, {
      version: "0", examiner: { name: signedIn?.examiner_name ?? "Solo", examiner_id: "E", organization: "" }, examiner_set: true,
      inference: { provider: "ollama", base_url: "", chat_model: "", embedding_model: "", ok: true, version: "", detail: "", running: [], network: "loopback" },
      jobs: [], resources: { disk: null, memory: null }, policy: { import_roots: [], path_import_enabled: false }, data_dir: "",
    });
  }
  if (path === "/api/cases") return answer(200, { cases: [caseInfo(CASE), caseInfo(OTHER_CASE)] });
  if (/^\/api\/cases\/[0-9-]+$/.test(path)) return answer(200, caseInfo(path.split("/").pop() as string));
  if (path.endsWith("/jobs")) {
    if (job) job.current += 1;                    // it goes on: the pages load their lists again
    const row = job && {
      id: 4, kind: job.kind, status: "running", active: true, params: {}, progress_current: job.current, progress_total: 100_000,
      message: "", error: "", created_at: "", dataset_id: null,
    };
    return answer(200, { jobs: row ? [row] : [] });
  }
  if (path.endsWith("/datasets")) return answer(200, { datasets: [] });
  if (path.endsWith("/sources")) return answer(200, { sources: [] });
  if (path.endsWith("/evidence")) return answer(200, { evidence_items: [] });
  if (path.endsWith("/index")) return answer(200, { embedded_chunks: 0, total_chunks: 0, detail: "" });
  if (path.endsWith("/pictures/list")) {
    return answer(200, { items: [], next_after_id: null, total: 1, with_description: 0, matching: 0, coverage_statement: "" });
  }
  return answer(404, { error: { code: "not_found", message: `no mock for ${key}` } });
}

/** What of the state belongs to an account, and the buttons that change it. */
function Chosen() {
  const app = useApp();
  return (
    <div>
      <p data-testid="chosen">{`${app.caseUuid ?? "no case"} | ${app.pinned.join(",") || "no pins"}`}</p>
      <button onClick={() => app.openCase(CASE)}>open the case</button>
      <button onClick={() => app.togglePin(7)}>pin</button>
      <button onClick={() => void post(`/api/cases/${CASE}/annotations`, { body: "x" }).catch(app.notifyError)}>save a note</button>
    </div>
  );
}

const page = () =>
  render(
    <StrictMode>
      <SessionGate>
        <AppProvider>
          <App />
          <Chosen />
        </AppProvider>
      </SessionGate>
    </StrictMode>,
  );
const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const press = (name: string) =>
  act(async () => {
    screen.getByRole("button", { name }).click();
    await vi.advanceTimersByTimeAsync(20);
  });
const chosen = () => screen.getByTestId("chosen").textContent;
const timed = (call: Call) => call.headers["X-ForAI-Timer"] === "1";

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  sessionStorage.clear();
  window.location.hash = "";
  [signedIn, accountsOn, job, calls] = [ADA, true, null, []];
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${String(input)}`;
    calls.push({ at: Date.now(), key, headers: { ...(init?.headers as Record<string, string>) } });
    return reply(key);
  });
});
afterEach(async () => {
  cleanup();
  setAccount(null);
  vi.unstubAllGlobals();
  vi.useRealTimers();
  // The environment gives a hashchange through a timer of the machine, a millisecond later. The
  // next test's clock waits without one, so the event of this test's end could arrive in the
  // next test after its clock had gone on, and was then somebody being there (it did, once, on
  // Windows, where the machine was slow just then). So it is waited for here.
  if (window.location.hash !== "") {
    const arrived = new Promise<void>((resolve) =>
      window.addEventListener("hashchange", () => resolve(), { once: true }),
    );
    window.location.hash = "";
    await arrived;
  }
});

describe("a page that nobody uses", () => {
  it("says of every request of an untouched hour, with a case open, that a timer made it", async () => {
    page();
    await pass(50);
    await press("open the case");
    expect(calls.some((c) => c.key === `GET /api/cases/${CASE}` && !timed(c))).toBe(true);   // somebody chose it
    calls = [];
    await pass(3_600_000);
    const counts = new Map<string, number>();
    for (const call of calls) counts.set(call.key, (counts.get(call.key) ?? 0) + 1);
    expect(counts.get("GET /api/status")).toBe(360);
    expect(counts.get(`GET /api/cases/${CASE}/index`)).toBe(360);
    expect(calls.filter((c) => !timed(c))).toEqual([]);
  });

  it.each([
    ["#/evidence", "ingest", ["GET /datasets", "GET /jobs", "GET /index"]],
    ["#/pictures", "picture_descriptions", ["GET /jobs", "POST /pictures/list"]],
  ])("says so on %s while a job runs there and the page loads what it changed", async (hash, kind, expected) => {
    job = { kind, current: 0 };
    page();
    await pass(50);
    await press("open the case");
    await act(async () => {
      window.location.hash = hash;
      await vi.advanceTimersByTimeAsync(6000);              // no longer the examiner's own doing
    });
    calls = [];
    await pass(3_600_000);
    const asked = new Set(calls.map((c) => c.key.replace(`/api/cases/${CASE}`, "")));
    for (const key of expected) expect(asked).toContain(key);
    expect(calls.length).toBeGreaterThan(3600);
    expect(calls.filter((c) => !timed(c))).toEqual([]);
  }, 60_000);

  it("marks a timer's request also while somebody uses the page, and nothing somebody asked for", async () => {
    page();
    await pass(50);
    await press("open the case");
    await pass(9000);
    calls = [];
    await act(async () => void window.dispatchEvent(new Event("wheel")));     // reading, not asking
    await pass(1500);                                                         // the timer is due in between
    expect(calls.map((c) => c.key)).toEqual(["GET /api/status", `GET /api/cases/${CASE}/index`]);
    expect(calls.every(timed)).toBe(true);
    calls = [];
    await press("save a note");
    expect(calls.map((c) => [c.key, timed(c)])).toEqual([[`POST /api/cases/${CASE}/annotations`, false]]);
  });

  it("marks what a page asks about a job while somebody reads it", async () => {
    job = { kind: "ingest", current: 0 };
    page();
    await pass(50);
    await press("open the case");
    await act(async () => {
      window.location.hash = "#/evidence";
      await vi.advanceTimersByTimeAsync(100);
    });
    calls = [];
    for (let second = 0; second < 30; second += 1) {
      await act(async () => void window.dispatchEvent(new Event("wheel")));
      await pass(1000);
    }
    expect(calls.filter((c) => c.key.endsWith("/jobs")).length).toBeGreaterThanOrEqual(19);
    expect(calls.filter((c) => !timed(c))).toEqual([]);
  });

  it.each(["keydown", "pointerdown", "click", "input", "change", "wheel", "drop", "hashchange"])(
    "takes %s for somebody being there",
    async (type) => {
      window.dispatchEvent(new Event("keydown"));      // in this test's own time
      await pass(5001);
      void get("/api/a").catch(() => undefined);
      window.dispatchEvent(new Event(type));
      void get("/api/b").catch(() => undefined);
      await pass(5000);
      void get("/api/c").catch(() => undefined);
      await pass(10);
      expect(calls.map(timed)).toEqual([true, false, false]);
    },
  );

  it("knows a request of a timer until the timer's function waits, not longer", async () => {
    await act(async () => void window.dispatchEvent(new Event("keydown")));
    onTimer(() => void get("/api/a").catch(() => undefined));
    expect(() =>
      onTimer(() => {
        throw new Error("x");
      }),
    ).toThrow("x");
    void get("/api/b").catch(() => undefined);
    await pass(5001);
    void get("/api/c").catch(() => undefined);
    await pass(10);
    expect(calls.map((c) => [c.key, timed(c)])).toEqual([["GET /api/a", true], ["GET /api/b", false], ["GET /api/c", true]]);
  });
});

describe("the next examiner on the same browser", () => {
  const usedByAda = async () => {
    const view = page();
    await pass(50);
    await press("open the case");
    await press("pin");
    expect(chosen()).toBe(`${CASE} | 7`);
    await act(async () => {
      window.location.hash = "#/search?q=a+name&a=12";
      await vi.advanceTimersByTimeAsync(20);
    });
    return view;
  };

  it("finds no case open, no record pinned and nothing in the address, and opens nothing", async () => {
    await usedByAda();
    signedIn = null;                                         // Ada's session ends
    await pass(10_000);
    expect(screen.getByRole("form", { name: "Sign in" })).toBeInTheDocument();
    expect(window.location.hash).toBe("");
    cleanup();                                               // the browser is closed and opened again
    signedIn = BEN;
    calls = [];
    page();
    await pass(50);
    expect(chosen()).toBe("no case | no pins");
    expect(calls.filter((c) => c.key.includes("/api/cases/"))).toEqual([]);
    expect(JSON.stringify({ ...localStorage })).not.toContain(CASE);
  });

  it("but the same examiner finds the case and the pins again, not the address", async () => {
    await usedByAda();
    signedIn = null;
    await pass(10_000);
    cleanup();
    signedIn = ADA;
    page();
    await pass(50);
    expect(chosen()).toBe(`${CASE} | 7`);
    expect(window.location.hash).toBe("");
  });

  it("keeps the address over a reload by the same examiner, and not for another in the same tab", async () => {
    (await usedByAda()).unmount();
    page();
    await pass(50);
    expect(window.location.hash).toBe("#/search?q=a+name&a=12");
    cleanup();
    signedIn = BEN;                                          // signed in in another tab; this one is reloaded
    page();
    await pass(50);
    expect(window.location.hash).toBe("");
    expect(chosen()).toBe("no case | no pins");
  });

  it("does not get what was chosen before there were accounts, and without accounts all is as it was", async () => {
    accountsOn = false;
    signedIn = null;
    const view = page();
    await pass(50);
    await press("open the case");
    await press("pin");
    expect(JSON.parse(localStorage.getItem("forai.case") as string)).toBe(CASE);
    expect(JSON.parse(localStorage.getItem(`forai.pins.${CASE}`) as string)).toEqual([7]);
    expect(calls.every((c) => !("X-ForAI-Account" in c.headers))).toBe(true);
    view.unmount();
    page();
    await pass(50);
    expect(chosen()).toBe(`${CASE} | 7`);
    cleanup();
    [accountsOn, signedIn] = [true, ADA];
    page();
    await pass(50);
    expect(chosen()).toBe("no case | no pins");
    await press("open the case");
    cleanup();
    [accountsOn, signedIn] = [false, null];                  // switched off again: not Ada's either
    page();
    await pass(50);
    expect(chosen()).toBe("no case | no pins");
  });
});

describe("what is stored for an account", () => {
  it("is read for that account alone, also when the other tab wrote it last", () => {
    writeOwned("forai.case", 1, CASE);
    expect(readOwned("forai.case", 1, "nothing")).toBe(CASE);
    expect(readOwned("forai.case", 2, "nothing")).toBe("nothing");
    expect(readOwned("forai.case", null, "nothing")).toBe("nothing");
    writeOwned("forai.case", null, CASE);
    expect(readOwned("forai.case", null, "nothing")).toBe(CASE);
    expect(readOwned("forai.case", 1, "nothing")).toBe("nothing");
    localStorage.setItem("forai.case", "not json");
    expect(readOwned("forai.case", 1, "nothing")).toBe("nothing");
  });
});

describe("another account signed in in a second tab", () => {
  it("takes the page away at the first answer for that account, and shows that account's own", async () => {
    page();
    await pass(50);
    await press("open the case");
    await press("pin");
    signedIn = BEN;
    calls = [];
    await pass(10_000);                                      // nobody touches it: the status line asks
    expect(calls[0].key).toBe("GET /api/status");
    expect(calls[0].headers["X-ForAI-Account"]).toBe("1");
    expect(calls[1].key).toBe("GET /api/session");           // before anything else is sent
    expect(calls.filter((c) => c.key.includes("/api/cases/"))).toEqual([]);
    expect(chosen()).toBe("no case | no pins");
    expect(screen.getAllByText(/Ben Examiner/).length).toBeGreaterThan(0);
    expect(calls.slice(2).every((c) => c.headers["X-ForAI-Account"] === "2")).toBe(true);
  });

  it("names the account an action is meant for, and shows and sends nothing until it knows who is there", async () => {
    page();
    await pass(50);
    await press("open the case");
    signedIn = BEN;
    let let_go: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => (let_go = resolve));
    const through = globalThis.fetch;
    vi.stubGlobal("fetch", async (input: string, init?: RequestInit) => {
      if (input === "/api/session") await gate;
      return through(input, init);
    });
    calls = [];
    await press("save a note");
    // The server refuses it by this header (test_accounts.py); it is not Ben's note.
    expect(calls.map((c) => [c.key, c.headers["X-ForAI-Account"]])).toEqual([[`POST /api/cases/${CASE}/annotations`, "1"]]);
    expect(screen.queryByTestId("chosen")).toBeNull();
    await expect(get("/api/cases")).rejects.toMatchObject({ code: "account_changed" });
    await expect(uploadRaw("/api/x", new Blob(["x"])).promise).rejects.toMatchObject({ code: "account_changed" });
    await expect(streamChat(CASE, {} as never, {})).rejects.toMatchObject({ code: "account_changed" });
    await pass(30_000);
    expect(calls).toHaveLength(1);
    let_go();
    await pass(50);
    expect(chosen()).toBe("no case | no pins");
  });

  it("does not hand on an answer to an upload or a question that was given to another account", async () => {
    const seen: string[] = [];
    class Xhr {
      status = 200;
      responseText = '{"secret": 1}';
      upload = {};
      onload: () => void = () => undefined;
      headers: Record<string, string> = {};
      open() {}
      setRequestHeader(name: string, value: string) {
        seen.push(`${name}: ${value}`);
      }
      getResponseHeader() {
        return "2";
      }
      send() {
        this.onload();
      }
    }
    vi.stubGlobal("XMLHttpRequest", Xhr);
    setAccount(1);
    await expect(uploadRaw("/api/x", new Blob(["x"])).promise).rejects.toMatchObject({ code: "account_changed" });
    expect(seen).toContain("X-ForAI-Account: 1");
    expect(seen).toContain("X-ForAI-Request: 1");
    setAccount(2);
    await expect(uploadRaw("/api/x", new Blob(["x"])).promise).resolves.toEqual({ secret: 1 });
    setAccount(1);
    signedIn = BEN;
    await expect(streamChat(CASE, {} as never, {})).rejects.toBeInstanceOf(ApiError);
    expect(calls).toHaveLength(1);
  });
});
