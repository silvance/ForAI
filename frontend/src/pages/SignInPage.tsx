// What is on the page while nobody is signed in: the sign-in, the making of the first
// account, and the choosing of a password that replaces one an administrator set.

import { useState, type FormEvent, type ReactNode } from "react";

import { post } from "../api/client";
import type { SignedIn } from "../api/types";
import { ErrorNote } from "../components/common";

export const MIN_PASSWORD = 12;

function Frame({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="signin">
      <section className="panel" aria-label={title}>
        <header>
          <h1>ForAI Workbench</h1>
        </header>
        <div className="body stack">
          <h2>{title}</h2>
          {children}
        </div>
      </section>
    </div>
  );
}

export function SignIn({ encrypted, onDone }: { encrypted: boolean; onDone: () => Promise<void> }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      await post("/api/session", { username: username.trim(), password });
      setError(null);
      await onDone();
    } catch (err) {
      setPassword("");
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Frame title="Sign in">
      <form className="stack" onSubmit={submit} aria-label="Sign in">
        <ErrorNote error={error} />
        <div className="field">
          <label htmlFor="signin-name">Sign-in name</label>
          <input
            id="signin-name"
            type="text"
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            required
            autoFocus
            maxLength={64}
            value={username}
            onChange={(e) => setUsername(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="signin-password">Password</label>
          <input
            id="signin-password"
            type="password"
            autoComplete="current-password"
            required
            maxLength={256}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </div>
        <div className="row">
          <button type="submit" className="btn primary" disabled={busy || !username.trim() || !password}>
            Sign in
          </button>
        </div>
        <p className="faint">
          What you do is recorded in the audit log under the examiner of your account, and so is every sign-in.
          {encrypted ? "" : " This connection is not encrypted: it is meant for use on the server machine itself."}
        </p>
      </form>
    </Frame>
  );
}

/** A password in the one form the server compares it in, however it was typed. */
function same(password: string): string {
  return password.normalize("NFKC");
}

function length(password: string): number {
  return Array.from(same(password)).length;
}

/** Two fields for a new password, and what the server will ask of it. */
export function NewPasswordFields({
  prefix,
  value,
  repeat,
  onValue,
  onRepeat,
}: {
  prefix: string;
  value: string;
  repeat: string;
  onValue: (value: string) => void;
  onRepeat: (value: string) => void;
}) {
  const short = value.length > 0 && length(value) < MIN_PASSWORD;
  const differ = repeat.length > 0 && same(repeat) !== same(value);
  return (
    <>
      <div className="field">
        <label htmlFor={`${prefix}-new`}>New password</label>
        <input
          id={`${prefix}-new`}
          type="password"
          autoComplete="new-password"
          required
          maxLength={256}
          value={value}
          onChange={(e) => onValue(e.target.value)}
        />
        <span className="hint">
          At least {MIN_PASSWORD} characters{short ? ` (${length(value)} so far)` : ""}. A sentence of several words
          is easier to keep than a short mix of signs.
        </span>
      </div>
      <div className="field">
        <label htmlFor={`${prefix}-repeat`}>The same once more</label>
        <input
          id={`${prefix}-repeat`}
          type="password"
          autoComplete="new-password"
          required
          maxLength={256}
          value={repeat}
          onChange={(e) => onRepeat(e.target.value)}
        />
        {differ ? <span className="hint">The two are not the same.</span> : null}
      </div>
    </>
  );
}

export function passwordReady(value: string, repeat: string): boolean {
  return length(value) >= MIN_PASSWORD && same(value) === same(repeat);
}

export function FirstAccount({ here, onDone }: { here: boolean; onDone: () => Promise<void> }) {
  const [username, setUsername] = useState("");
  const [name, setName] = useState("");
  const [examinerId, setExaminerId] = useState("");
  const [organization, setOrganization] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  if (!here) {
    return (
      <Frame title="No account exists yet">
        <p role="status">
          The first account of this workbench is made on the server machine itself, in one of two ways. Nobody can sign
          in before that.
        </p>
        <ul>
          <li>In a browser there, under the address 127.0.0.1, if the workbench listens on it.</li>
          <li>
            With the command <span className="mono">scripts\start-forai.bat --first-account SIGN-IN-NAME</span> there. It
            always works, and is the only way when the configuration names one network address as{" "}
            <span className="mono">host</span>.
          </li>
        </ul>
        <div className="row">
          <button className="btn" onClick={() => void onDone()}>
            Look again
          </button>
        </div>
      </Frame>
    );
  }

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      await post("/api/accounts/first", {
        username: username.trim(),
        examiner_name: name.trim(),
        examiner_id: examinerId.trim(),
        organization: organization.trim(),
        password,
      });
      await post("/api/session", { username: username.trim(), password });
      setError(null);
      await onDone();
    } catch (err) {
      setError(err);
      await onDone();
    } finally {
      setBusy(false);
    }
  };

  return (
    <Frame title="Make the first account">
      <p className="muted">
        Accounts are switched on for this workbench and none exists. The first account is an administrator: it makes
        the accounts of the other examiners. This can be done only here, on the server machine, and only once.
      </p>
      <form className="stack" onSubmit={submit} aria-label="First account">
        <ErrorNote error={error} />
        <div className="field">
          <label htmlFor="first-username">Sign-in name</label>
          <input
            id="first-username"
            type="text"
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            required
            maxLength={64}
            value={username}
            onChange={(e) => setUsername(e.target.value)}
          />
          <span className="hint">Letters a to z, digits, and . _ - between them. It cannot be changed later.</span>
        </div>
        <div className="field">
          <label htmlFor="first-name">Examiner name</label>
          <input id="first-name" type="text" required maxLength={200} value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="first-id">Examiner ID / badge</label>
          <input
            id="first-id"
            type="text"
            required
            maxLength={100}
            value={examinerId}
            onChange={(e) => setExaminerId(e.target.value)}
          />
          <span className="hint">Recorded with every audit entry. It cannot be changed later.</span>
        </div>
        <div className="field">
          <label htmlFor="first-org">Organization</label>
          <input
            id="first-org"
            type="text"
            maxLength={200}
            value={organization}
            onChange={(e) => setOrganization(e.target.value)}
          />
        </div>
        <NewPasswordFields prefix="first" value={password} repeat={repeat} onValue={setPassword} onRepeat={setRepeat} />
        <div className="row">
          <button
            type="submit"
            className="btn primary"
            disabled={busy || !username.trim() || !name.trim() || !examinerId.trim() || !passwordReady(password, repeat)}
          >
            Make the account and sign in
          </button>
        </div>
        <p className="faint">
          Nobody can read this password afterwards, and nothing sends it anywhere. If it is lost and there is no other
          administrator, see the deployment guide.
        </p>
      </form>
    </Frame>
  );
}

export function ChoosePassword({
  account,
  onDone,
  onSignOut,
}: {
  account: SignedIn | null;
  onDone: () => Promise<void>;
  onSignOut: () => Promise<void>;
}) {
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      await post("/api/session/password", { current_password: current, new_password: password });
      setError(null);
      await onDone();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Frame title="Choose a password of your own">
      <p className="muted">
        {account ? `${account.examiner_name} (${account.examiner_id}): t` : "T"}he password of this account was set by
        an administrator. Replace it before anything else, so that nobody but you can act under your name.
      </p>
      <form className="stack" onSubmit={submit} aria-label="Choose a password">
        <ErrorNote error={error} />
        <div className="field">
          <label htmlFor="choose-current">The password you were given</label>
          <input
            id="choose-current"
            type="password"
            autoComplete="current-password"
            required
            autoFocus
            maxLength={256}
            value={current}
            onChange={(e) => setCurrent(e.target.value)}
          />
        </div>
        <NewPasswordFields prefix="choose" value={password} repeat={repeat} onValue={setPassword} onRepeat={setRepeat} />
        <div className="row">
          <button type="submit" className="btn primary" disabled={busy || !current || !passwordReady(password, repeat)}>
            Save the password
          </button>
          <button type="button" className="btn" onClick={() => void onSignOut()}>
            Sign out
          </button>
        </div>
      </form>
    </Frame>
  );
}
