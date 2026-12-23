import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, api, errorMessage, get, post } from "../api/client";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

describe("api client", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("returns parsed JSON on success and sends JSON bodies", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, { ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(post("/api/x", { a: 1 })).resolves.toEqual({ ok: true });
    const init = fetchMock.mock.calls[0][1];
    expect(init.method).toBe("POST");
    expect(init.body).toBe('{"a":1}');
    expect(init.headers["Content-Type"]).toBe("application/json");
  });

  it("marks every request as coming from the application", async () => {
    // The server refuses state-changing requests without this header (a page from another
    // origin cannot add it), so it must be on every call the UI makes.
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(jsonResponse(200, {})));
    vi.stubGlobal("fetch", fetchMock);
    await post("/api/x", {});
    await api("DELETE", "/api/x");
    await api("PUT", "/api/x", { a: 1 });
    for (const call of fetchMock.mock.calls) expect(call[1].headers["X-ForAI-Request"]).toBe("1");
  });

  it("does not send a body for GET", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, {}));
    vi.stubGlobal("fetch", fetchMock);
    await get("/api/status");
    expect(fetchMock.mock.calls[0][1].body).toBeUndefined();
  });

  it("maps the error envelope to ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse(409, { error: { code: "case_archived", message: "The case is archived." } })),
    );
    const error = (await get("/api/x").catch((e: unknown) => e)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(409);
    expect(error.code).toBe("case_archived");
    expect(error.caseArchived).toBe(true);
    expect(error.examinerRequired).toBe(false);
    expect(errorMessage(error)).toBe("The case is archived.");
  });

  it("flags HTTP 428 as examiner profile required", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse(428, { error: { code: "examiner_required", message: "Set an examiner profile first." } }),
      ),
    );
    const error = (await post("/api/cases", {}).catch((e: unknown) => e)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(428);
    expect(error.examinerRequired).toBe(true);
    expect(error.message).toBe("Set an examiner profile first.");
  });

  it("recognises the duplicate_source conflict code", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse(409, { error: { code: "duplicate_source", message: "already ingested" } })),
    );
    const error = (await post("/api/x", {}).catch((e: unknown) => e)) as ApiError;
    expect(error.code).toBe("duplicate_source");
  });

  it("falls back to a generic message for non-JSON error bodies", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<html>oops</html>", { status: 500 })));
    const error = (await get("/api/x").catch((e: unknown) => e)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("http_error");
    expect(error.message).toContain("500");
  });

  it("reports an unreachable server as a network error", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const error = (await api("GET", "/api/x").catch((e: unknown) => e)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("network");
    expect(error.status).toBe(0);
  });
});
