export function readJson<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key);
    return raw === null ? fallback : (JSON.parse(raw) as T);
  } catch {
    return fallback;
  }
}

export function writeJson(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Ignore quota or privacy-mode failures.
  }
}

// What an examiner chose - the open case, the pinned records - belongs to their account. It
// is stored with the account's id and read for no other. Without accounts (null) the value
// itself is stored, as it was before there were any.

const CHOSEN = /^forai\.(case$|pins\.)/;
const TAB_ACCOUNT = "forai.account";

function owned(stored: unknown): stored is { account: number; value: unknown } {
  return typeof stored === "object" && stored !== null && !Array.isArray(stored) && "account" in stored;
}

export function readOwned<T>(key: string, account: number | null, fallback: T): T {
  const stored = readJson<unknown>(key, null);
  if (stored === null) return fallback;
  if (account === null) return owned(stored) ? fallback : (stored as T);
  return owned(stored) && stored.account === account ? (stored.value as T) : fallback;
}

export function writeOwned(key: string, account: number | null, value: unknown): void {
  writeJson(key, account === null ? value : { account, value });
}

/** The address holds record ids and search text of whoever used the page. */
function resetAddress(): void {
  if (window.location.hash) {
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
  }
}

/** Before the page is shown for this account: take away what others chose here, and the
 * address if this tab was another account's. */
export function enterAccount(account: number): void {
  try {
    if ((sessionStorage.getItem(TAB_ACCOUNT) ?? String(account)) !== String(account)) resetAddress();
    sessionStorage.setItem(TAB_ACCOUNT, String(account));
    for (const key of Object.keys(localStorage)) {
      if (!CHOSEN.test(key)) continue;
      const stored = readJson<unknown>(key, null);
      if (!owned(stored) || stored.account !== account) localStorage.removeItem(key);
    }
  } catch {
    // No storage: then nothing of anybody is kept in it either.
  }
}

/** Nobody is signed in: the next one starts at the beginning. */
export function leaveAccount(): void {
  resetAddress();
}
