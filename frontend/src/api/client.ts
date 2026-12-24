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
 * has to be replaced first. Set by the part of the page that shows the sign-in. */
let sessionListener: (() => void) | null = null;

export function watchSession(listener: (() => void) | null): void {
  sessionListener = listener;
}

function noticed(error: ApiError): ApiError {
  const ended =
    (error.status === 401 && error.code === "sign_in_required") ||
    (error.status === 403 && error.code === "password_change_required");
  if (ended) sessionListener?.();
  return error;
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

/** Required by the server on every state-changing request (see backend/forai/security.py):
 * a page from another origin cannot add it. */
export const REQUEST_HEADERS: Record<string, string> = { "X-ForAI-Request": "1" };

export async function api<T>(
  method: string,
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const init: RequestInit = { method, signal, headers: { ...REQUEST_HEADERS } };
  if (body !== undefined) {
    init.body = JSON.stringify(body);
    (init.headers as Record<string, string>)["Content-Type"] = "application/json";
  }
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch (err) {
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
    xhr.open("POST", path);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    for (const [name, value] of Object.entries(REQUEST_HEADERS)) xhr.setRequestHeader(name, value);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onProgress) onProgress(event.loaded, event.total);
    };
    xhr.onerror = () => reject(new ApiError(0, "network", "The upload failed (connection lost)."));
    xhr.onabort = () => reject(new ApiError(0, "aborted", "Upload cancelled."));
    xhr.onload = () => {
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
