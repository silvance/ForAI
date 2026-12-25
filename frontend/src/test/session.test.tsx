import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { get } from "../api/client";
import { AccountsAdmin, OwnAccount } from "../components/Accounts";
import { passwordReady } from "../pages/SignInPage";
import { AppProvider, useApp } from "../state/app";
import { SessionGate, useSession } from "../state/session";

const ADA = { id: 1, username: "ada", examiner_name: "Ada Admin", examiner_id: "EX-ADA", organization: "Lab", role: "administrator" };
const BEN = { id: 2, username: "ben", examiner_name: "Ben Examiner", examiner_id: "EX-BEN", organization: "", role: "examiner" };
const OFF = { accounts: false, signed_in: false, account: null, must_change_password: false, first_account: false, encrypted: false };
const OUT = { ...OFF, accounts: true, idle_minutes: 30 };

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

type Reply = (body: unknown) => Response;

function server(routes: Record<string, Reply>) {
  const calls: { key: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${String(input)}`;
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      calls.push({ key, body });
      return routes[key] ? routes[key](body) : json(404, { error: { code: "not_found", message: `no mock for ${key}` } });
    }),
  );
  return calls;
}

function Inside() {
  const session = useSession();
  return (
    <div>
      <p>THE CASE DATA</p>
      <p>{session.accounts ? `signed in as ${session.account?.username} (${session.administrator ? "admin" : "examiner"})` : "no accounts"}</p>
      <button onClick={() => void get("/api/cases").catch(() => undefined)}>ask</button>
      <button onClick={() => void session.signOut()}>out</button>
    </div>
  );
}

const gate = () =>
  render(
    <SessionGate>
      <Inside />
    </SessionGate>,
  );

describe("signing in", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.unstubAllGlobals());

  it("shows the application at once where accounts are off, and the one examiner may do everything", async () => {
    const calls = server({ "GET /api/session": () => json(200, OFF) });
    gate();
    expect(await screen.findByText("no accounts")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Sign in" })).toBeNull();
    expect(calls.map((c) => c.key)).toEqual(["GET /api/session"]);
  });

  it("shows nothing of the application until the server says that somebody is signed in", async () => {
    let session: unknown = OUT;
    const calls = server({
      "GET /api/session": () => json(200, session),
      "POST /api/session": (body) => {
        const sent = body as { username: string; password: string };
        if (sent.password !== "the right password") {
          return json(401, { error: { code: "sign_in_failed", message: "the sign-in name or the password is not right" } });
        }
        session = { ...OUT, signed_in: true, account: BEN };
        return json(200, { account: BEN, must_change_password: false });
      },
    });
    gate();
    const form = await screen.findByRole("form", { name: "Sign in" });
    expect(screen.queryByText("THE CASE DATA")).toBeNull();
    expect(form).toHaveTextContent("This connection is not encrypted");
    const button = screen.getByRole("button", { name: "Sign in" });
    expect(button).toBeDisabled();

    await userEvent.type(screen.getByLabelText("Sign-in name"), "  ben ");
    await userEvent.type(screen.getByLabelText("Password"), "a wrong password");
    await userEvent.click(button);
    expect(await screen.findByText("the sign-in name or the password is not right")).toBeInTheDocument();
    expect(screen.getByLabelText("Password")).toHaveValue("");      // not left standing in the field
    expect(screen.queryByText("THE CASE DATA")).toBeNull();

    await userEvent.type(screen.getByLabelText("Password"), "the right password");
    await userEvent.click(button);
    expect(await screen.findByText("signed in as ben (examiner)")).toBeInTheDocument();
    expect(screen.getByText("THE CASE DATA")).toBeInTheDocument();
    expect(calls.filter((c) => c.key === "POST /api/session").map((c) => c.body)).toEqual([
      { username: "ben", password: "a wrong password" },
      { username: "ben", password: "the right password" },
    ]);
    // Nothing of a password is kept by the page.
    expect(JSON.stringify({ ...localStorage })).not.toContain("password");
  });

  it("takes everything off the page when any request finds the session ended", async () => {
    let session: unknown = { ...OUT, signed_in: true, account: ADA };
    server({
      "GET /api/session": () => json(200, session),
      "GET /api/cases": () => json(401, { error: { code: "sign_in_required", message: "sign in first" } }),
    });
    gate();
    expect(await screen.findByText("signed in as ada (admin)")).toBeInTheDocument();
    session = OUT;                                   // idled out on the server
    await userEvent.click(screen.getByRole("button", { name: "ask" }));
    expect(await screen.findByRole("form", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByText("THE CASE DATA")).toBeNull();
  });

  it("does not take a refusal of another kind for the end of the session", async () => {
    const calls = server({
      "GET /api/session": () => json(200, { ...OUT, signed_in: true, account: BEN }),
      "GET /api/cases": () => json(403, { error: { code: "administrator_required", message: "only an administrator can do this" } }),
    });
    gate();
    await screen.findByText("signed in as ben (examiner)");
    await userEvent.click(screen.getByRole("button", { name: "ask" }));
    await waitFor(() => expect(calls.some((c) => c.key === "GET /api/cases")).toBe(true));
    expect(screen.getByText("THE CASE DATA")).toBeInTheDocument();
    expect(calls.filter((c) => c.key === "GET /api/session")).toHaveLength(1);
  });

  it("signs out on the server and then shows the sign-in", async () => {
    let session: unknown = { ...OUT, signed_in: true, account: ADA };
    const calls = server({
      "GET /api/session": () => json(200, session),
      "DELETE /api/session": () => {
        session = OUT;
        return json(200, { signed_in: false });
      },
    });
    gate();
    await screen.findByText("signed in as ada (admin)");
    await userEvent.click(screen.getByRole("button", { name: "out" }));
    expect(await screen.findByRole("form", { name: "Sign in" })).toBeInTheDocument();
    expect(calls.map((c) => c.key)).toContain("DELETE /api/session");
    expect(screen.queryByText("THE CASE DATA")).toBeNull();
  });

  it("asks for a password of one's own before anything else, when an administrator set the present one", async () => {
    let session: unknown = { ...OUT, signed_in: true, account: BEN, must_change_password: true };
    const calls = server({
      "GET /api/session": () => json(200, session),
      "POST /api/session/password": () => {
        session = { ...OUT, signed_in: true, account: BEN };
        return json(200, { must_change_password: false });
      },
    });
    gate();
    expect(await screen.findByRole("form", { name: "Choose a password" })).toBeInTheDocument();
    expect(screen.queryByText("THE CASE DATA")).toBeNull();
    const save = screen.getByRole("button", { name: "Save the password" });
    await userEvent.type(screen.getByLabelText("The password you were given"), "given-by-ada-0001");
    await userEvent.type(screen.getByLabelText("New password"), "short");
    await userEvent.type(screen.getByLabelText("The same once more"), "short");
    expect(save).toBeDisabled();
    expect(screen.getByText(/At least 12 characters \(5 so far\)/)).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("New password"));
    await userEvent.type(screen.getByLabelText("New password"), "ben chose this one");
    await userEvent.clear(screen.getByLabelText("The same once more"));
    await userEvent.type(screen.getByLabelText("The same once more"), "ben chose that one");
    expect(save).toBeDisabled();
    expect(screen.getByText("The two are not the same.")).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("The same once more"));
    await userEvent.type(screen.getByLabelText("The same once more"), "ben chose this one");
    await userEvent.click(save);
    expect(await screen.findByText("THE CASE DATA")).toBeInTheDocument();
    expect(calls.find((c) => c.key === "POST /api/session/password")?.body).toEqual({
      current_password: "given-by-ada-0001",
      new_password: "ben chose this one",
    });
  });

  it("counts and compares a new password in the form the server compares it in", () => {
    // Twelve letters, each typed as a letter and a separate accent; and a wide "ａ".
    expect(passwordReady("e\u0301".repeat(12), "\u00e9".repeat(12))).toBe(true);
    expect(passwordReady("e\u0301".repeat(11), "e\u0301".repeat(11))).toBe(false);
    expect(passwordReady("\uff41".repeat(12), "a".repeat(12))).toBe(true);
    expect(passwordReady("\u{1f600}".repeat(11), "\u{1f600}".repeat(11))).toBe(false);     // characters, not halves
    expect(passwordReady("a".repeat(12), "a".repeat(11) + "b")).toBe(false);
  });

  it("offers the first account only in a browser on the server machine", async () => {
    server({ "GET /api/session": () => json(200, { ...OUT, first_account: "elsewhere" }) });
    const view = gate();
    expect(await screen.findByText(/made on the server machine itself/)).toBeInTheDocument();
    // Both ways, because the first does not exist where the server listens on one network address only.
    expect(screen.getByText(/under the address 127\.0\.0\.1/)).toBeInTheDocument();
    expect(screen.getByText("scripts\\start-forai.bat --first-account SIGN-IN-NAME")).toBeInTheDocument();
    expect(screen.queryByRole("form")).toBeNull();
    view.unmount();

    let session: unknown = { ...OUT, first_account: "here" };
    const calls = server({
      "GET /api/session": () => json(200, session),
      "POST /api/accounts/first": () => json(201, { ...ADA, disabled: false, must_change_password: false }),
      "POST /api/session": () => {
        session = { ...OUT, signed_in: true, account: ADA };
        return json(200, { account: ADA, must_change_password: false });
      },
    });
    gate();
    await screen.findByRole("form", { name: "First account" });
    await userEvent.type(screen.getByLabelText("Sign-in name"), "ada");
    await userEvent.type(screen.getByLabelText("Examiner name"), "Ada Admin");
    await userEvent.type(screen.getByLabelText("Examiner ID / badge"), "EX-ADA");
    await userEvent.type(screen.getByLabelText("New password"), "first-password-ada");
    await userEvent.type(screen.getByLabelText("The same once more"), "first-password-ada");
    await userEvent.click(screen.getByRole("button", { name: "Make the account and sign in" }));
    expect(await screen.findByText("signed in as ada (admin)")).toBeInTheDocument();
    expect(calls.find((c) => c.key === "POST /api/accounts/first")?.body).toEqual({
      username: "ada",
      examiner_name: "Ada Admin",
      examiner_id: "EX-ADA",
      organization: "",
      password: "first-password-ada",
    });
  });

  it("says so when the server cannot be reached, and tries again when asked", async () => {
    let up = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        if (!up) throw new TypeError("failed to fetch");
        return json(200, OFF);
      }),
    );
    gate();
    expect(await screen.findByText("The workbench server cannot be reached.")).toBeInTheDocument();
    expect(screen.queryByText("THE CASE DATA")).toBeNull();
    up = true;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("THE CASE DATA")).toBeInTheDocument();
  });
});

describe("accounts in Settings", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.unstubAllGlobals());

  const accounts = [
    { ...ADA, disabled: false, must_change_password: false, created_at: "2026-12-24T10:00:00.000000Z", created_by: "first account", updated_at: "" },
    { ...BEN, examiner_name: "Ben\u202e Examiner", disabled: false, must_change_password: true, created_at: "2026-12-24T11:00:00.000000Z", created_by: "EX-ADA", updated_at: "" },
  ];

  let log: unknown = { entries: [], verification: { ok: true }, accounts: { ok: true, accounts: 2, problems: [], problems_at_least: false } };

  function settings(extra: Record<string, Reply> = {}) {
    const calls = server({
      "GET /api/session": () => json(200, { ...OUT, signed_in: true, account: ADA }),
      "GET /api/accounts": () => json(200, { accounts, signed_in: 2 }),
      "GET /api/audit?newest_first=true&limit=200": () => json(200, log),
      "GET /api/status": () => json(503, { error: { code: "x", message: "not in this test" } }),
      "GET /api/cases": () => json(200, { cases: [] }),
      ...extra,
    });
    render(
      <SessionGate>
        <AppProvider>
          <OwnAccount />
          <AccountsAdmin />
        </AppProvider>
      </SessionGate>,
    );
    return calls;
  }

  it("lists the accounts with an unseen character in a name written out", async () => {
    settings();
    const table = await screen.findByRole("table", { name: "Accounts" });
    expect(table).toHaveTextContent("Ben[U+202E] Examiner");
    expect(table.textContent).not.toContain("\u202e");
    expect(table).toHaveTextContent("password to be replaced");
    expect(screen.getByText(/2 account\(s\); 2 session\(s\) open now/)).toBeInTheDocument();
    // One's own password is not set from the list: that takes the current password.
    expect(screen.getAllByRole("button", { name: "Set password…" })).toHaveLength(1);
  });

  it("changes a name and an organization, says what was changed, and shows the entry of the log", async () => {
    let ben = { ...BEN, disabled: false, must_change_password: false, created_at: "2025-01-01T00:00:00Z", created_by: "EX-ADA" };
    let entries = [{ seq: 1, ts: "2025-01-01T00:00:00Z", actor_name: "Ada", actor_id: "EX-ADA", action: "account.created", payload_json: "{}" }];
    const calls = server({
      "GET /api/session": () => json(200, { ...OUT, signed_in: true, account: ADA }),
      "GET /api/status": () => json(404, {}),
      "GET /api/cases": () => json(200, { cases: [] }),
      "GET /api/accounts": () => json(200, { accounts: [ben], signed_in: 1 }),
      "GET /api/audit?newest_first=true&limit=200": () => json(200, { entries, verification: { ok: true }, accounts: null }),
      "PATCH /api/accounts/2": (body) => {
        // The server stores a name without what cannot be seen; the page says what is stored.
        ben = { ...ben, ...(body as object), examiner_name: "Ben Married" };
        entries = [{ ...entries[0], seq: 2, action: "account.changed" }, ...entries];
        return json(200, ben);
      },
    });
    const Said = () => <div role="status">{useApp().toasts.map((toast) => toast.text)}</div>;
    render(
      <SessionGate>
        <AppProvider>
          <AccountsAdmin />
          <Said />
        </AppProvider>
      </SessionGate>,
    );
    const log = await screen.findByRole("table", { name: "Workbench log" });
    expect(within(log).queryByText("account.changed")).toBeNull();
    await userEvent.click(await screen.findByRole("button", { name: "Change name or organization…" }));
    const form = screen.getByRole("form", { name: "Name and organization of ben" });
    const save = within(form).getByRole("button", { name: "Save for ben" });
    expect(save).toBeDisabled();                     // nothing is changed yet
    const name = within(form).getByLabelText("Examiner name");
    expect(name).toHaveValue("Ben Examiner");
    await userEvent.clear(name);
    expect(save).toBeDisabled();
    await userEvent.type(name, " Ben Married\u200b");
    await userEvent.type(within(form).getByLabelText("Organization"), "Lab Two");
    await userEvent.click(save);
    expect(await screen.findByText("ben: the name is now “Ben Married” and the organization is now “Lab Two”.")).toBeInTheDocument();
    expect(calls.find((c) => c.key === "PATCH /api/accounts/2")?.body).toEqual({ examiner_name: "Ben Married\u200b", organization: "Lab Two" });
    expect(screen.queryByRole("form", { name: "Name and organization of ben" })).toBeNull();
    expect(await within(screen.getByRole("table", { name: "Accounts" })).findByText("Ben Married")).toBeInTheDocument();
    // The log below shows the entry without being asked to.
    expect(await within(screen.getByRole("table", { name: "Workbench log" })).findByText("account.changed")).toBeInTheDocument();
  });

  it("disables an account, gives a role and sets a password through the server", async () => {
    const calls = settings({
      "PATCH /api/accounts/2": (body) => json(200, { ...accounts[1], ...(body as object) }),
      "POST /api/accounts/2/password": () => json(200, accounts[1]),
    });
    await screen.findByRole("table", { name: "Accounts" });
    await userEvent.selectOptions(screen.getByLabelText("Role of ben"), "administrator");
    await userEvent.click(screen.getAllByRole("button", { name: "Disable" })[1]);
    await userEvent.click(screen.getByRole("button", { name: "Set password…" }));
    const form = screen.getByRole("form", { name: "New password for ben" });
    const [first, second] = Array.from(form.querySelectorAll("input"));
    await userEvent.type(first, "set-by-ada-00002");
    await userEvent.type(second, "set-by-ada-00002");
    await userEvent.click(screen.getByRole("button", { name: "Set the password of ben" }));
    await waitFor(() => expect(calls.some((c) => c.key === "POST /api/accounts/2/password")).toBe(true));
    expect(calls.filter((c) => c.key.startsWith("PATCH")).map((c) => c.body)).toEqual([
      { role: "administrator" },
      { disabled: true },
    ]);
    expect(calls.find((c) => c.key === "POST /api/accounts/2/password")?.body).toEqual({ password: "set-by-ada-00002" });
  });

  it("makes an account and shows the server's refusal as it is", async () => {
    let refuse = true;
    const calls = settings({
      "POST /api/accounts": () =>
        refuse
          ? json(409, { error: { code: "account_exists", message: "this sign-in name is taken" } })
          : json(201, accounts[1]),
    });
    const form = await screen.findByRole("form", { name: "New account" });
    const field = (label: string) => form.querySelector(`#${label}`) as HTMLInputElement;
    await userEvent.type(field("new-username"), "cy");
    await userEvent.type(field("new-name"), "Cy Examiner");
    await userEvent.type(field("new-id"), "EX-CY");
    await userEvent.type(field("new-new"), "given-by-ada-0003");
    await userEvent.type(field("new-repeat"), "given-by-ada-0003");
    await userEvent.click(screen.getByRole("button", { name: "Make the account" }));
    expect(await screen.findByText("this sign-in name is taken")).toBeInTheDocument();
    expect(field("new-username")).toHaveValue("cy");                 // what was typed is still there
    refuse = false;
    await userEvent.click(screen.getByRole("button", { name: "Make the account" }));
    await waitFor(() => expect(field("new-username")).toHaveValue(""));
    expect(field("new-new")).toHaveValue("");
    expect(calls.filter((c) => c.key === "POST /api/accounts")[1].body).toEqual({
      username: "cy",
      examiner_name: "Cy Examiner",
      examiner_id: "EX-CY",
      organization: "",
      role: "examiner",
      password: "given-by-ada-0003",
    });
  });

  it("shows the workbench's own log, and says when the stored accounts differ from it", async () => {
    log = {
      entries: [
        { seq: 3, ts: "2026-12-24T12:00:02.000000Z", actor_name: "system", actor_id: "system", action: "account.sign_in_failed",
          payload_json: JSON.stringify({ username: null, known_name: false, address: "10.0.0.66", closed_for_seconds: 30 }) },
        { seq: 2, ts: "2026-12-24T12:00:01.000000Z", actor_name: "Ada\u202e Admin", actor_id: "EX-ADA", action: "account.changed",
          payload_json: JSON.stringify({ username: "ben", after: { role: "administrator" } }) },
        { seq: 1, ts: "2026-12-24T12:00:00.000000Z", actor_name: "Ada Admin", actor_id: "EX-ADA", action: "account.signed_in",
          payload_json: "not json <script>" },
      ],
      verification: { ok: true },
      accounts: { ok: false, accounts: 2, problems: [{ account: "ben", problem: "differs from what the log says in: role" }], problems_at_least: false },
    };
    settings();
    const table = await screen.findByRole("table", { name: "Workbench log" });
    expect(table).toHaveTextContent("the workbench itself");
    expect(table).toHaveTextContent("a name no account has · from 10.0.0.66 · closed for 30 s");
    expect(table).toHaveTextContent('ben · now {"role":"administrator"}');
    expect(table).toHaveTextContent("Ada[U+202E] Admin (EX-ADA)");
    expect(table.querySelector("script")).toBeNull();
    expect(
      screen.getByText(/The accounts as they are stored differ from what this log says was done to them: ben: differs from what the log says in: role\./),
    ).toBeInTheDocument();
    expect(screen.queryByText(/The stored accounts agree/)).toBeNull();
    log = { entries: [], verification: { ok: true }, accounts: { ok: true, accounts: 2, problems: [], problems_at_least: false } };
  });

  it("changes one's own password with the current one and empties the fields", async () => {
    const calls = settings({ "POST /api/session/password": () => json(200, { must_change_password: false }) });
    const form = await screen.findByRole("form", { name: "Change password" });
    const field = (id: string) => form.querySelector(`#${id}`) as HTMLInputElement;
    await userEvent.type(field("own-current"), "first-password-ada");
    await userEvent.type(field("own-new"), "ada has a new one");
    await userEvent.type(field("own-repeat"), "ada has a new one");
    await userEvent.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByText("changed")).toBeInTheDocument();
    expect([field("own-current").value, field("own-new").value, field("own-repeat").value]).toEqual(["", "", ""]);
    expect(calls.find((c) => c.key === "POST /api/session/password")?.body).toEqual({
      current_password: "first-password-ada",
      new_password: "ada has a new one",
    });
  });
});
