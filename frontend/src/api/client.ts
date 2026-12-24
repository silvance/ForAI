// Thin fetch wrapper. All requests are same-origin; no external hosts. Where accounts are
// switched on, the browser adds the session cookie by itself: this code never sees it.

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }

  /** The examiner profile must be set in Settings before this action is allowed. */
  get examinerRequired(): boolean {
    return this.status === 428 || this.code === "examiner_required";
  }

  get caseArchived(): boolean {
    return this.code === "case_archived";
  }
}

/** Called when the server says that there is no session (any more), or that the password
 * has to be replaced first ("ended"), or that this browser is signed in to another account
 * than the page is shown for ("other"). Set by the part of the page that shows the sign-in. */
type SessionListener = (what: "ended" | "other") => void;
let sessionListener: SessionListener | null = null;

export function watchSession(listener: SessionListener | null): void {
  sessionListener = listener;
}

/** The account this page is shown for; null without accounts and while nobody is signed in.
 * Two tabs share the browser's one session: after another sign-in in the other tab, this
 * page would act under that account with what it holds of the former one. */
let account: number | null = null;
let otherAccount = false;

export function setAccount(id: number | null): void {
  account = id;
  otherAccount = false;
}

const OTHER_ACCOUNT = "Another account is signed in in this browser now. Nothing was done.";
const SESSION_PATH = "/api/session"; // asks who is signed in, whoever that is

/** Refuse to send anything once the page is known to belong to another account. */
function checkBefore(path: string): void {
  if (otherAccount && path !== SESSION_PATH) throw new ApiError(409, "account_changed", OTHER_ACCOUNT);
}

/** Refuse to hand on an answer that was given to another account than the page's. */
function checkAnswer(path: string, answered: string | null): void {
  if (path === SESSION_PATH || account === null || answered === null || answered === String(account)) return;
  if (!otherAccount) {
    otherAccount = true;
    sessionListener?.("other");
  }
  throw new ApiError(409, "account_changed", OTHER_ACCOUNT);
}

function noticed(error: ApiError): ApiError {
  const ended =
    (error.status === 401 && error.code === "sign_in_required") ||
    (error.status === 403 && error.code === "password_change_required");
  if (ended) sessionListener?.("ended");
  return error;
}

// What nobody asked for does not keep a session in use (see backend/forai/security.py): a
// request made by a timer says so, and so does one sent while nobody has touched the page
// for some seconds - a list that is loaded again because a job, asked about by a timer, went
// on. A request that somebody did ask for and that is sent late costs nothing by saying so:
// the one it followed counted, and so did its end.
const TOUCHED_FOR_MS = 5000;
const TOUCHES = ["keydown", "pointerdown", "click", "input", "change", "wheel", "drop", "hashchange"];
let touched = Date.now();
let timers = 0;
for (const type of TOUCHES) {
  window.addEventListener(type, () => (touched = Date.now()), { capture: true, passive: true });
}

/** Run what a timer runs. The requests it sends before it first waits are marked. */
export function onTimer<T>(run: () => T): T {
  timers += 1;
  try {
    return run();
  } finally {
    timers -= 1;
  }
}

/** Whether a timer is running this: to be asked before the first wait. */
export function isOnTimer(): boolean {
  return timers > 0;
}

export async function errorFromResponse(response: Response): Promise<ApiError> {
  let code = "http_error";
  let message = `Request failed (HTTP ${response.status})`;
  try {
    const body = await response.json();
    if (body && typeof body === "object" && body.error) {
      code = String(body.error.code ?? code);
      message = String(body.error.message ?? message);
    }
  } catch {
    // Non-JSON error body: keep the generic message.
  }
  return noticed(new ApiError(response.status, code, message));
}

/** What every request carries. The first is required by the server on every state-changing
 * request (see backend/forai/security.py): a page from another origin cannot add it. */
function requestHeaders(): Record<string, string> {
  const headers: Record<string, string> = { "X-ForAI-Request": "1" };
  if (isOnTimer() || Math.abs(Date.now() - touched) > TOUCHED_FOR_MS) headers["X-ForAI-Timer"] = "1";
  if (account !== null) headers["X-ForAI-Account"] = String(account);
  return headers;
}

/** ``fetch`` to this server, for the account the page is shown for and no other. */
export async function send(path: string, init: RequestInit): Promise<Response> {
  checkBefore(path);
  const response = await fetch(path, {
    ...init,
    headers: { ...requestHeaders(), ...(init.headers as Record<string, string> | undefined) },
  });
  checkAnswer(path, response.headers.get("X-ForAI-Account"));
  return response;
}

export async function api<T>(
  method: string,
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const init: RequestInit = { method, signal };
  if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers = { "Content-Type": "application/json" };
  }
  let response: Response;
  try {
    response = await send(path, init);
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new ApiError(0, "network", "The workbench server cannot be reached.");
  }
  if (!response.ok) throw await errorFromResponse(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const get = <T>(path: string, signal?: AbortSignal) => api<T>("GET", path, undefined, signal);
export const post = <T>(path: string, body?: unknown, signal?: AbortSignal) =>
  api<T>("POST", path, body ?? {}, signal);
export const put = <T>(path: string, body: unknown) => api<T>("PUT", path, body);
export const patch = <T>(path: string, body: unknown) => api<T>("PATCH", path, body);
export const del = <T>(path: string, body?: unknown) => api<T>("DELETE", path, body);

/** Send a file as the raw request body with upload progress (XMLHttpRequest). */
export function uploadRaw<T>(
  path: string,
  file: Blob,
  onProgress?: (sent: number, total: number) => void,
): { promise: Promise<T>; abort: () => void } {
  const xhr = new XMLHttpRequest();
  const promise = new Promise<T>((resolve, reject) => {
    checkBefore(path);
    xhr.open("POST", path);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    for (const [name, value] of Object.entries(requestHeaders())) xhr.setRequestHeader(name, value);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onProgress) onProgress(event.loaded, event.total);
    };
    xhr.onerror = () => reject(new ApiError(0, "network", "The upload failed (connection lost)."));
    xhr.onabort = () => reject(new ApiError(0, "aborted", "Upload cancelled."));
    xhr.onload = () => {
      try {
        checkAnswer(path, xhr.getResponseHeader("X-ForAI-Account"));
      } catch (err) {
        reject(err);
        return;
      }
      let parsed: unknown = null;
      try {
        parsed = JSON.parse(xhr.responseText);
      } catch {
        parsed = null;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(parsed as T);
        return;
      }
      const error = (parsed as { error?: { code?: string; message?: string } } | null)?.error;
      reject(
        noticed(
          new ApiError(
            xhr.status,
            error?.code ?? "http_error",
            error?.message ?? `Upload failed (HTTP ${xhr.status})`,
          ),
        ),
      );
    };
    xhr.send(file);
  });
  return { promise, abort: () => xhr.abort() };
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return String(err);
}
