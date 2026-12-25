// Who is signed in, where accounts are switched on. Nothing of the application is on the
// page until the server has said that there is a session: when one ends, everything that
// was shown is taken away, not covered.

import { createContext, Fragment, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

import { del, errorMessage, get, setAccount, watchSession } from "../api/client";
import type { SessionInfo, SignedIn } from "../api/types";
import { enterAccount, leaveAccount } from "../lib/storage";
import { ChoosePassword, FirstAccount, SignIn } from "../pages/SignInPage";

export interface SessionState {
  /** Whether this workbench has accounts at all. Without, there is one examiner profile. */
  accounts: boolean;
  account: SignedIn | null;
  /** Without accounts the one examiner may do everything. */
  administrator: boolean;
  encrypted: boolean;
  idleMinutes: number | null;
  signOut: () => Promise<void>;
  /** Asks again who is signed in: after a change to the own account. */
  refresh: () => Promise<void>;
}

const NONE: SessionState = {
  accounts: false,
  account: null,
  administrator: true,
  encrypted: false,
  idleMinutes: null,
  signOut: async () => undefined,
  refresh: async () => undefined,
};

const SessionContext = createContext<SessionState>(NONE);

export function useSession(): SessionState {
  return useContext(SessionContext);
}

/** Before anything is shown: whose page this is from now on. */
function belongsTo(info: SessionInfo): void {
  const id = info.accounts && info.signed_in && info.account ? info.account.id : null;
  setAccount(id);
  if (id !== null) enterAccount(id);
  else if (info.accounts) leaveAccount();
}

export function SessionGate({ children }: { children: ReactNode }) {
  const [info, setInfo] = useState<SessionInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const found = await get<SessionInfo>("/api/session");
      belongsTo(found);
      setInfo(found);
      setError(null);
    } catch (err) {
      setInfo(null);
      setError(errorMessage(err));
    }
  }, []);

  useEffect(() => {
    void refresh();
    watchSession((what) => {
      // Of another account nothing of this page may stay, not even while asking.
      if (what === "other") setInfo(null);
      void refresh();
    });
    return () => watchSession(null);
  }, [refresh]);

  const signOut = useCallback(async () => {
    try {
      await del("/api/session");
    } finally {
      await refresh();
    }
  }, [refresh]);

  const value = useMemo<SessionState>(
    () =>
      info && info.accounts
        ? {
            accounts: true,
            account: info.account,
            administrator: info.account?.role === "administrator",
            encrypted: info.encrypted,
            idleMinutes: info.idle_minutes ?? null,
            signOut,
            refresh,
          }
        : NONE,
    [info, signOut, refresh],
  );

  if (!info) {
    return (
      <div className="signin">
        <div className="panel">
          <div className="body stack">
            <strong>ForAI Workbench</strong>
            <span role="status">{error ?? "Connecting to the workbench server…"}</span>
            {error ? (
              <div className="row">
                <button className="btn" onClick={() => void refresh()}>
                  Try again
                </button>
              </div>
            ) : null}
          </div>
        </div>
      </div>
    );
  }
  if (info.accounts && info.first_account) {
    return <FirstAccount here={info.first_account === "here"} onDone={refresh} />;
  }
  if (info.accounts && !info.signed_in) {
    return <SignIn encrypted={info.encrypted} onDone={refresh} />;
  }
  if (info.accounts && info.must_change_password) {
    return <ChoosePassword account={info.account} onDone={refresh} onSignOut={signOut} />;
  }
  return (
    <SessionContext.Provider value={value}>
      <Fragment key={info.account?.id ?? "none"}>{children}</Fragment>
    </SessionContext.Provider>
  );
}
