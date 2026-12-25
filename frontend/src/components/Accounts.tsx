// Settings, where accounts are switched on: one's own account and password, and for an
// administrator the accounts of the others.

import { useCallback, useEffect, useState, type FormEvent } from "react";

import { get, patch, post } from "../api/client";
import type { Account, AccountRole } from "../api/types";
import { formatUtc } from "../lib/format";
import { NewPasswordFields, passwordReady } from "../pages/SignInPage";
import { useApp } from "../state/app";
import { useSession } from "../state/session";
import { ErrorNote, Note } from "./common";

const WORKBENCH_LOG_CHANGED = "forai:workbench-log-changed";

/** Something was done here that the workbench's own log has an entry of: shown there at once. */
export function announceWorkbenchLogChanged(): void {
  window.dispatchEvent(new Event(WORKBENCH_LOG_CHANGED));
}

export function OwnAccount() {
  const session = useSession();
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const account = session.account;
  if (!account) return null;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setSaved(false);
    try {
      await post("/api/session/password", { current_password: current, new_password: password });
      setError(null);
      setSaved(true);
      announceWorkbenchLogChanged();
      setCurrent("");
      setPassword("");
      setRepeat("");
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="stack">
      <div className="kv">
        <div className="k">Examiner name</div>
        <div className="v">{account.examiner_name}</div>
        <div className="k">Examiner ID / badge</div>
        <div className="v mono">{account.examiner_id}</div>
        <div className="k">Organization</div>
        <div className="v">{account.organization || "—"}</div>
        <div className="k">Sign-in name</div>
        <div className="v mono">{account.username}</div>
        <div className="k">Role</div>
        <div className="v">{account.role}</div>
      </div>
      <p className="faint">
        Recorded with every audit entry, case, import and AI run you make. These come from your account; an
        administrator changes the name, the organization and the role. The identifier and the sign-in name never
        change.
        {session.idleMinutes ? ` A session that is not used for ${session.idleMinutes} minutes ends.` : ""}
      </p>
      <form className="stack" onSubmit={submit} aria-label="Change password">
        <h3>Change password</h3>
        <ErrorNote error={error} />
        <div className="form-grid">
          <div className="field">
            <label htmlFor="own-current">Current password</label>
            <input
              id="own-current"
              type="password"
              autoComplete="current-password"
              required
              maxLength={256}
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
            />
          </div>
          <NewPasswordFields prefix="own" value={password} repeat={repeat} onValue={setPassword} onRepeat={setRepeat} />
        </div>
        <div className="row">
          <button type="submit" className="btn" disabled={busy || !current || !passwordReady(password, repeat)}>
            Change password
          </button>
          {saved ? <span className="badge ok">changed</span> : null}
          <span className="faint">Other browsers signed in to this account are signed out.</span>
        </div>
      </form>
    </div>
  );
}

function NewAccountForm({ onMade }: { onMade: () => void }) {
  const [username, setUsername] = useState("");
  const [name, setName] = useState("");
  const [examinerId, setExaminerId] = useState("");
  const [organization, setOrganization] = useState("");
  const [role, setRole] = useState<AccountRole>("examiner");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      await post("/api/accounts", {
        username: username.trim(),
        examiner_name: name.trim(),
        examiner_id: examinerId.trim(),
        organization: organization.trim(),
        role,
        password,
      });
      setError(null);
      for (const clear of [setUsername, setName, setExaminerId, setOrganization, setPassword, setRepeat]) clear("");
      setRole("examiner");
      onMade();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="stack" onSubmit={submit} aria-label="New account">
      <h3>New account</h3>
      <ErrorNote error={error} />
      <div className="form-grid">
        <div className="field">
          <label htmlFor="new-username">Sign-in name</label>
          <input
            id="new-username"
            type="text"
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            required
            maxLength={64}
            value={username}
            onChange={(e) => setUsername(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="new-name">Examiner name</label>
          <input id="new-name" type="text" required maxLength={200} value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="new-id">Examiner ID / badge</label>
          <input
            id="new-id"
            type="text"
            required
            maxLength={100}
            value={examinerId}
            onChange={(e) => setExaminerId(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="new-org">Organization</label>
          <input id="new-org" type="text" maxLength={200} value={organization} onChange={(e) => setOrganization(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="new-role">Role</label>
          <select id="new-role" value={role} onChange={(e) => setRole(e.target.value as AccountRole)}>
            <option value="examiner">examiner</option>
            <option value="administrator">administrator</option>
          </select>
        </div>
        <NewPasswordFields prefix="new" value={password} repeat={repeat} onValue={setPassword} onRepeat={setRepeat} />
      </div>
      <div className="row">
        <button
          type="submit"
          className="btn primary"
          disabled={busy || !username.trim() || !name.trim() || !examinerId.trim() || !passwordReady(password, repeat)}
        >
          Make the account
        </button>
        <span className="faint">
          Give the password to its owner in person. It has to be replaced at the first sign-in. The sign-in name and
          the identifier cannot be changed afterwards, and an account is never deleted, only disabled.
        </span>
      </div>
    </form>
  );
}

function AccountRow({ account, own, onChanged }: { account: Account; own: boolean; onChanged: () => void }) {
  const app = useApp();
  const [setting, setSetting] = useState(false);
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(account.examiner_name);
  const [organization, setOrganization] = useState(account.organization);
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [busy, setBusy] = useState(false);

  const change = async (body: Record<string, unknown>, done: string | ((now: Account) => string)) => {
    setBusy(true);
    try {
      const now = await patch<Account>(`/api/accounts/${account.id}`, body);
      app.notify(typeof done === "string" ? done : done(now), "ok");
      onChanged();
      return true;
    } catch (err) {
      app.notifyError(err);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const edits = {
    ...(name.trim() !== account.examiner_name ? { examiner_name: name.trim() } : {}),
    ...(organization.trim() !== account.organization ? { organization: organization.trim() } : {}),
  };
  const beginEditing = () => {
    setName(account.examiner_name);
    setOrganization(account.organization);
    setSetting(false);
    setEditing(!editing);
  };
  const saveDetails = async (event: FormEvent) => {
    event.preventDefault();
    // What was changed is said with the values the server stored, not with what was typed.
    const saved = await change(edits, (now) => {
      const said = [];
      if (now.examiner_name !== account.examiner_name) said.push(`the name is now “${now.examiner_name}”`);
      if (now.organization !== account.organization) {
        said.push(now.organization ? `the organization is now “${now.organization}”` : "the organization is now empty");
      }
      return said.length ? `${account.username}: ${said.join(" and ")}.` : `${account.username}: nothing was changed.`;
    });
    if (saved) setEditing(false);
  };

  const setPasswordFor = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      await post(`/api/accounts/${account.id}/password`, { password });
      app.notify(`A new password is set for ${account.username}. It has to be replaced at the next sign-in.`, "ok");
      setSetting(false);
      setPassword("");
      setRepeat("");
      onChanged();
    } catch (err) {
      app.notifyError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <tr>
        <td className="mono">{account.username}</td>
        <td>
          {account.examiner_name}
          {own ? <span className="faint"> (you)</span> : null}
        </td>
        <td className="mono">{account.examiner_id}</td>
        <td>{account.organization}</td>
        <td>
          <select
            aria-label={`Role of ${account.username}`}
            value={account.role}
            disabled={busy}
            onChange={(e) => void change({ role: e.target.value }, `${account.username} is now ${e.target.value}.`)}
          >
            <option value="examiner">examiner</option>
            <option value="administrator">administrator</option>
          </select>
        </td>
        <td>
          {account.disabled ? <span className="badge danger">disabled</span> : <span className="badge ok">active</span>}
          {account.must_change_password ? <span className="badge warn">password to be replaced</span> : null}
        </td>
        <td className="faint">
          {formatUtc(account.created_at)} by {account.created_by}
        </td>
        <td>
          <div className="row">
            <button
              className="btn small"
              disabled={busy}
              onClick={() =>
                void change(
                  { disabled: !account.disabled },
                  account.disabled
                    ? `${account.username} can sign in again.`
                    : `${account.username} is disabled and signed out.`,
                )
              }
            >
              {account.disabled ? "Enable" : "Disable"}
            </button>
            <button className="btn small" disabled={busy} aria-expanded={editing} onClick={beginEditing}>
              Change name or organization…
            </button>
            {own ? null : (
              <button
                className="btn small"
                disabled={busy}
                onClick={() => {
                  setEditing(false);
                  setSetting(!setting);
                }}
              >
                Set password…
              </button>
            )}
          </div>
        </td>
      </tr>
      {editing ? (
        <tr>
          <td colSpan={8}>
            <form className="stack" onSubmit={saveDetails} aria-label={`Name and organization of ${account.username}`}>
              <div className="form-grid">
                <div className="field">
                  <label htmlFor={`edit-name-${account.id}`}>Examiner name</label>
                  <input
                    id={`edit-name-${account.id}`}
                    type="text"
                    required
                    maxLength={200}
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label htmlFor={`edit-org-${account.id}`}>Organization</label>
                  <input
                    id={`edit-org-${account.id}`}
                    type="text"
                    maxLength={200}
                    value={organization}
                    onChange={(e) => setOrganization(e.target.value)}
                  />
                </div>
              </div>
              <div className="row">
                <button type="submit" className="btn" disabled={busy || !name.trim() || Object.keys(edits).length === 0}>
                  Save for {account.username}
                </button>
                <button type="button" className="btn" disabled={busy} onClick={() => setEditing(false)}>
                  Cancel
                </button>
                <span className="faint">
                  Holds for what is recorded from now on. Entries made before keep the name they were made under; the
                  sign-in name and the identifier never change.
                </span>
              </div>
            </form>
          </td>
        </tr>
      ) : null}
      {setting ? (
        <tr>
          <td colSpan={8}>
            <form className="stack" onSubmit={setPasswordFor} aria-label={`New password for ${account.username}`}>
              <div className="form-grid">
                <NewPasswordFields
                  prefix={`set-${account.id}`}
                  value={password}
                  repeat={repeat}
                  onValue={setPassword}
                  onRepeat={setRepeat}
                />
              </div>
              <div className="row">
                <button type="submit" className="btn" disabled={busy || !passwordReady(password, repeat)}>
                  Set the password of {account.username}
                </button>
                <span className="faint">
                  Signs {account.username} out everywhere. The password has to be replaced at the next sign-in.
                </span>
              </div>
            </form>
          </td>
        </tr>
      ) : null}
    </>
  );
}

interface LogEntry {
  seq: number;
  ts: string;
  actor_name: string;
  actor_id: string;
  action: string;
  payload_json: string;
}

interface WorkbenchLog {
  entries: LogEntry[];
  verification: { ok: boolean };
  accounts: { ok: boolean; accounts: number; problems: { account: string; problem: string }[]; problems_at_least: boolean } | null;
}

const LOG_SHOWN = 200;

/** What an entry of the workbench's log says, in a few words. The entry itself is shown
 * as it is stored; nothing here is taken for more than text. */
function detail(entry: LogEntry): string {
  let payload: Record<string, unknown> = {};
  try {
    const parsed: unknown = JSON.parse(entry.payload_json);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) payload = parsed as Record<string, unknown>;
  } catch {
    return "";
  }
  const text = (name: string) => (typeof payload[name] === "string" ? (payload[name] as string) : "");
  const parts = [];
  if (text("username")) parts.push(text("username"));
  if (payload["known_name"] === false) parts.push("a name no account has");
  if (text("address")) parts.push(`from ${text("address")}`);
  if (typeof payload["closed_for_seconds"] === "number" && payload["closed_for_seconds"] > 0) {
    parts.push(`closed for ${payload["closed_for_seconds"]} s`);
  }
  if (payload["after"] && typeof payload["after"] === "object") parts.push(`now ${JSON.stringify(payload["after"])}`);
  if (text("how")) parts.push(text("how"));
  if (text("file_name")) parts.push(text("file_name"));
  if (text("case_number")) parts.push(`case ${text("case_number")}`);
  return parts.join(" · ");
}

export function WorkbenchLog() {
  const [log, setLog] = useState<WorkbenchLog | null>(null);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(() => {
    get<WorkbenchLog>(`/api/audit?newest_first=true&limit=${LOG_SHOWN}`)
      .then((got) => {
        setLog(got);
        setError(null);
      })
      .catch(setError);
  }, []);

  useEffect(() => {
    load();
    window.addEventListener(WORKBENCH_LOG_CHANGED, load);
    return () => window.removeEventListener(WORKBENCH_LOG_CHANGED, load);
  }, [load]);

  return (
    <div className="stack">
      <div className="row">
        <h3>The workbench's own log</h3>
        <button className="btn small" onClick={load}>
          Refresh
        </button>
      </div>
      <ErrorNote error={error} />
      {log && !log.verification.ok ? (
        <Note kind="error">The chain of this log does not verify: an entry was changed, removed or added outside the workbench.</Note>
      ) : null}
      {log?.accounts && !log.accounts.ok ? (
        <Note kind="error">
          The accounts as they are stored differ from what this log says was done to them:{" "}
          {log.accounts.problems.map((p) => `${p.account}: ${p.problem}`).join("; ")}
          {log.accounts.problems_at_least ? "; and more" : ""}. Something other than the workbench changed them.
        </Note>
      ) : null}
      {log ? (
        <div className="table-scroll" style={{ maxHeight: 320 }}>
          <table className="plain" aria-label="Workbench log">
            <thead>
              <tr>
                <th className="num">Entry</th>
                <th>Time (UTC)</th>
                <th>Who</th>
                <th>Action</th>
                <th>About</th>
              </tr>
            </thead>
            <tbody>
              {log.entries.map((entry) => (
                <tr key={entry.seq}>
                  <td className="num mono">{entry.seq}</td>
                  <td className="mono">{formatUtc(entry.ts)}</td>
                  <td>
                    {entry.actor_id === "system" ? "the workbench itself" : `${entry.actor_name} (${entry.actor_id})`}
                  </td>
                  <td className="mono">{entry.action}</td>
                  <td>{detail(entry)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <span className="muted">Loading…</span>
      )}
      <span className="faint">
        The newest {LOG_SHOWN} entries: sign-ins and failed sign-ins, changes to accounts and settings, cases made,
        imported and deleted, files fetched from the exports folder. What is done inside a case is in that case's own audit log.
        {log?.accounts?.ok ? " The stored accounts agree with what this log says was done to them." : ""}
      </span>
    </div>
  );
}

export function AccountsAdmin() {
  const app = useApp();
  const session = useSession();
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [signedIn, setSignedIn] = useState(0);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(() => {
    get<{ accounts: Account[]; signed_in: number }>("/api/accounts")
      .then((got) => {
        setAccounts(got.accounts);
        setSignedIn(got.signed_in);
        setError(null);
      })
      .catch(setError);
  }, []);

  useEffect(load, [load]);
  const changed = (own: boolean) => {
    load();
    announceWorkbenchLogChanged();
    if (own) {
      void session.refresh();
      void app.refreshStatus();
    }
  };

  return (
    <div className="stack">
      <ErrorNote error={error} />
      <Note kind="info">
        Every account can open every case of this workbench: there are no permissions per case. What each examiner
        does is in the audit log of the case under the name and identifier of the account, and the first time in a
        session that an examiner opens a case is an entry of its own.
      </Note>
      {accounts ? (
        <div className="table-scroll">
          <table className="plain" aria-label="Accounts">
            <thead>
              <tr>
                <th>Sign-in name</th>
                <th>Examiner</th>
                <th>Identifier</th>
                <th>Organization</th>
                <th>Role</th>
                <th>State</th>
                <th>Made</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {accounts.map((account) => (
                <AccountRow
                  key={account.id}
                  account={account}
                  own={account.id === session.account?.id}
                  onChanged={() => changed(account.id === session.account?.id)}
                />
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <span className="muted">Loading…</span>
      )}
      <span className="faint">
        {accounts ? `${accounts.length} account(s); ${signedIn} session(s) open now.` : ""} Sign-ins, failed sign-ins
        and every change to an account are in the workbench's own log.
      </span>
      <NewAccountForm onMade={() => changed(false)} />
      <WorkbenchLog />
    </div>
  );
}
