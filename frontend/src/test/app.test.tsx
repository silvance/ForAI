import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import { AppProvider } from "../state/app";

const baseStatus = {
  version: "0.1.0",
  examiner: { name: "", examiner_id: "", organization: "" },
  examiner_set: false,
  inference: {
    provider: "ollama",
    base_url: "http://127.0.0.1:11434",
    chat_model: "",
    embedding_model: "",
    ok: false,
    version: "",
    detail: "connection refused",
    network: "loopback",
    encrypted: false,
    running: [],
  },
  jobs: [],
  resources: { disk: { total: 1000, free: 500 }, memory: null },
  policy: { allow_lan_inference: false, allow_public_inference: false, path_import_enabled: false, import_roots: [], bind_host: "127.0.0.1", inference_ca: null },
  data_dir: "/data",
};

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function installFetch(overrides: Record<string, (init?: RequestInit) => Response> = {}) {
  const calls: { url: string; method: string }[] = [];
  const handler = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method });
    const key = `${method} ${url}`;
    if (overrides[key]) return overrides[key](init);
    if (url === "/api/status") return json(200, baseStatus);
    if (url === "/api/cases") return json(200, { cases: [] });
    return json(404, { error: { code: "not_found", message: `no mock for ${key}` } });
  });
  vi.stubGlobal("fetch", handler);
  return calls;
}

function renderApp(hash: string) {
  window.location.hash = hash;
  return render(
    <AppProvider>
      <App />
    </AppProvider>,
  );
}

describe("application shell", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => {
    vi.unstubAllGlobals();
    window.location.hash = "";
  });

  it("shows the navigation, the examiner banner with a link to Settings, and the status bar", async () => {
    installFetch();
    renderApp("#/");
    const nav = screen.getByRole("navigation", { name: "Main navigation" });
    for (const label of ["Dashboard", "Cases", "Evidence", "Search", "AI Analysis", "Audit Log", "Settings"]) {
      expect(within(nav).getByRole("link", { name: new RegExp(label) })).toBeInTheDocument();
    }
    const banner = await screen.findByText(/No examiner profile is set/);
    expect(within(banner.closest(".banner") as HTMLElement).getByRole("link", { name: "Open Settings" })).toHaveAttribute(
      "href",
      "#/settings",
    );
    const status = screen.getByLabelText("Status bar");
    await waitFor(() => expect(status).toHaveTextContent("Inference: offline"));
    expect(status).toHaveTextContent("http://127.0.0.1:11434");
    expect(status).toHaveTextContent("Chat: not selected");
    expect(status).toHaveTextContent("No jobs running");
  });

  it("shows an empty state on case-bound pages until a case is open", async () => {
    installFetch();
    renderApp("#/search");
    expect(await screen.findByText("No case is open")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to Cases" })).toHaveAttribute("href", "#/cases");
    expect(screen.getByRole("link", { name: /Search/ })).toHaveAttribute("aria-current", "page");
  });

  it("forgets a stored case that no longer exists", async () => {
    localStorage.setItem("forai.case", JSON.stringify("gone-uuid"));
    installFetch({
      "GET /api/cases/gone-uuid": () => json(404, { error: { code: "not_found", message: "case not found" } }),
    });
    renderApp("#/evidence");
    expect(await screen.findByText("No case is open")).toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem("forai.case") as string)).toBeNull();
  });

  it("explains a 428 response when creating a case without an examiner profile", async () => {
    installFetch({
      "POST /api/cases": () =>
        json(428, { error: { code: "examiner_required", message: "Set the examiner profile before changing data." } }),
    });
    renderApp("#/cases");
    await userEvent.click(await screen.findByRole("button", { name: /New case/ }));
    const dialog = screen.getByRole("dialog", { name: "New case" });
    await userEvent.type(within(dialog).getByLabelText("Case number"), "C-1");
    await userEvent.type(within(dialog).getByLabelText("Case name"), "Test");
    await userEvent.click(within(dialog).getByRole("button", { name: "Create case" }));
    const alert = await within(dialog).findByRole("alert");
    expect(alert).toHaveTextContent("Set the examiner profile before changing data.");
    expect(within(alert).getByRole("link", { name: "Open Settings" })).toHaveAttribute("href", "#/settings");
  });

  it("opens the shortcut help with ? and closes it with Escape", async () => {
    installFetch();
    renderApp("#/");
    await screen.findByText(/No examiner profile is set/);
    await userEvent.keyboard("?");
    const help = screen.getByRole("dialog", { name: "Keyboard shortcuts" });
    // A page has one name: the one in the navigation.
    const pages = within(screen.getByRole("navigation", { name: "Main navigation", hidden: true }))
      .getAllByRole("link", { hidden: true })
      .map((link) => link.textContent?.replace(link.querySelector(".key")?.textContent ?? "", ""));
    expect(pages).toHaveLength(16);
    expect(pages).toContain("Notes");
    for (const page of pages) expect(within(help).getByText(`Go to ${page}`)).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("navigates with g then a letter", async () => {
    installFetch({
      "GET /api/settings": () => json(200, { examiner: baseStatus.examiner, inference: { provider: "ollama", base_url: "http://127.0.0.1:11434", api_key_set: false, chat_model: "", embedding_model: "", num_ctx: 8192, max_output_tokens: 1024, temperature: 0.1, seed: 0, think: null, keep_alive: "10m", connect_timeout_s: 5, request_timeout_s: 600, embed_batch_size: 32, max_concurrent_generations: 2, embed_document_prefix: "", embed_query_prefix: "", retrieval_top_k: 8, history_turns: 2 } }),
    });
    renderApp("#/");
    await screen.findByText(/No examiner profile is set/);
    await userEvent.keyboard("gt");
    await waitFor(() => expect(window.location.hash).toBe("#/settings"));
    expect(await screen.findByRole("heading", { name: "Settings", level: 1 })).toBeInTheDocument();
    expect(await screen.findByLabelText("Examiner name")).toBeInTheDocument();
    // The API key field is write-only.
    expect(await screen.findByLabelText("API key (optional)")).toHaveValue("");
  });

  it("says when passages were too long for the embedding model, or when that cannot be known", async () => {
    const caseInfo = {
      case_uuid: "c1", case_number: "SYN-1", name: "Synthetic", description: "", examiner_name: "E", examiner_id: "1",
      organization: "", status: "open", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
      created_with: "0.1.0", counts: { evidence_items: 0, datasets: 1, artifacts: 9, ai_runs: 0 },
      audit_head: { seq: 3, hash: "ab".repeat(32) },
    };
    const index = {
      total_chunks: 9, embedded_chunks: 9, embedding_model: "embed:latest", detail: "", shortened_chunks: 4,
      shortening_reported: true,
      active_index: { id: 1, model: "embed:latest", model_digest: "d", dimensions: 8, row_count: 9 },
    };
    const routes = (current: typeof index) => ({
      "GET /api/cases": () => json(200, { cases: [caseInfo] }),
      "GET /api/cases/c1": () => json(200, caseInfo),
      "GET /api/cases/c1/index": () => json(200, current),
      "GET /api/cases/c1/evidence": () => json(200, { evidence_items: [] }),
      "GET /api/cases/c1/sources": () => json(200, { sources: [] }),
      "GET /api/cases/c1/datasets": () => json(200, { datasets: [] }),
      "GET /api/cases/c1/jobs": () => json(200, { jobs: [] }),
    });
    localStorage.setItem("forai.case", JSON.stringify("c1"));
    installFetch(routes(index));
    const first = renderApp("#/evidence");
    expect(await screen.findByText(/4 passage\(s\) are longer than the embedding model accepts/)).toBeInTheDocument();
    expect(screen.queryByText(/does not say whether it shortened/)).not.toBeInTheDocument();
    first.unmount();

    installFetch(routes({ ...index, shortened_chunks: 0, shortening_reported: false }));
    const second = renderApp("#/evidence");
    expect(await screen.findByText(/does not say whether it shortened passages/)).toBeInTheDocument();
    expect(screen.queryByText(/are longer than the embedding model accepts/)).not.toBeInTheDocument();
    second.unmount();

    // An index older than the record of shortened passages: the server's reason is shown.
    const older = { ...index, shortened_chunks: 0, shortening_reported: false,
      shortening_unknown: "part of this index was built before shortened passages were recorded" };
    installFetch(routes(older));
    renderApp("#/evidence");
    expect(await screen.findByText(/Not known: part of this index was built before/)).toBeInTheDocument();
    expect(screen.queryByText(/This type of endpoint does not say/)).not.toBeInTheDocument();
  });
});
