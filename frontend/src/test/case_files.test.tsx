// What the pages say when something could not be kept, or cannot be told: an answer that was
// not stored, older files in the exports folder, source files beyond the first page.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { AnalysisPage } from "../pages/AnalysisPage";
import { CasesPage } from "../pages/CasesPage";
import { EvidencePage } from "../pages/EvidencePage";
import { AppProvider, useApp } from "../state/app";

const CASE = {
  case_uuid: "u-1", case_number: "A/1", name: "One", status: "open", description: "", created_at: "2025-01-01T00:00:00Z",
  updated_at: "2025-01-01T00:00:00Z", counts: { evidence_items: 0, datasets: 0, artifacts: 3, ai_runs: 0 },
  audit_head: { seq: 1, hash: "0" },
};
const STATUS = {
  version: "0", examiner: { name: "T", examiner_id: "T", organization: "" }, examiner_set: true, jobs: [],
  inference: { provider: "ollama", base_url: "http://127.0.0.1:1", chat_model: "m", embedding_model: "", ok: true,
    version: "", detail: "", network: "loopback", encrypted: false, running: [] },
  resources: { disk: { total: 1, free: 1 }, memory: null }, data_dir: "/d",
  policy: { allow_lan_inference: false, allow_public_inference: false, path_import_enabled: false, import_roots: [],
    bind_host: "127.0.0.1", inference_ca: null },
};

function serve(answers: Record<string, unknown>): string[] {
  const asked: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${String(input)}`;
    asked.push(key);
    const all: Record<string, unknown> = {
      "GET /api/status": STATUS, "GET /api/cases": { cases: [CASE] }, "GET /api/cases/u-1": CASE,
      "GET /api/cases/u-1/evidence": { evidence_items: [] }, "GET /api/cases/u-1/datasets": { datasets: [] },
      "GET /api/cases/u-1/jobs": { jobs: [] }, "GET /api/cases/u-1/conversations": { conversations: [] },
      "GET /api/cases/u-1/facets": { artifact_types: [], timestamp_statuses: [], datasets: [], evidence_items: [],
        totals: { artifacts: 3, with_timestamp: 0, flagged: 0, duplicates: 0 }, date_range: { min: null, max: null } },
      "GET /api/cases/u-1/index": { total_chunks: 5, embedded_chunks: 2, withdrawn_chunks: 3, embedding_model: "e",
        detail: "", shortened_chunks: 0, shortening_reported: true, active_index: null },
      ...answers,
    };
    const found = all[key];
    if (found instanceof Response) return found;
    if (found === undefined) return new Response(JSON.stringify({ error: { code: "not_found", message: key } }),
      { status: 404, headers: { "Content-Type": "application/json" } });
    return new Response(JSON.stringify(found), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  return asked;
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem("forai.case", JSON.stringify("u-1"));
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.location.hash = "";
});

it("keeps an answer on the page that could not be stored, and says so", async () => {
  const events: [string, unknown][] = [
    ["run", { run_uuid: "r", conversation_id: 7, model: "m", model_digest: "", sources: [], coverage_statement: "c",
      warnings: [] }],
    ["token", { content: "The van was blue." }],
    ["final", { run_id: null, run_uuid: "r", status: "completed", code: "run_not_recorded",
      error: "This answer could NOT be recorded in the case", response_text: "The van was blue.", validation: {},
      stats: {}, warnings: [], audit_seq: null, conversation_id: 7 }],
  ];
  serve({
    "POST /api/cases/u-1/chat": new Response(
      events.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join(""),
      { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    "GET /api/cases/u-1/ai-runs?conversation_id=7&limit=100": { runs: [] },
  });
  render(<AppProvider><AnalysisPage caseUuid="u-1" params={{}} /></AppProvider>);
  const ask = await screen.findByRole("textbox", { name: "Question about the evidence" });
  await waitFor(() => expect(ask).toBeEnabled());
  await userEvent.type(ask, "What colour?");
  await waitFor(() => expect(screen.getByRole("button", { name: "Ask" })).toBeEnabled());
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  const kept = await screen.findByRole("article", { name: "Answer that was not recorded" });
  expect(kept).toHaveTextContent("could NOT be recorded");
  expect(kept).toHaveTextContent("The van was blue.");
  await userEvent.click(within(kept).getByRole("button", { name: "Put away" }));
  expect(screen.queryByRole("article", { name: "Answer that was not recorded" })).toBeNull();
});

const runOf = (id: number) => ({ id, run_uuid: `r${id}`, conversation_id: 7, kind: "chat", status: "completed", examiner_name: "T",
  examiner_id: "T", started_at: "2025-01-01T00:00:00Z", finished_at: "2025-01-01T00:00:00Z", model: "m", model_digest: "",
  question: `Question ${id}?`, error: "", response_text: "An answer.", thinking_text: "", sources: [], options: {}, scope: {},
  retrieval: {}, messages: [], response_stats: {}, validation: { segments: [], run_warnings: [] }, model_details: {},
  review: { status: "unreviewed", note: "", reviewer_name: "", reviewer_id: "", reviewed_at: null } });

it("says how many questions and conversations it shows, and shows the earlier ones when asked", async () => {
  const conversation = (id: number) => ({ id, title: `Talk ${id}`, created_at: "2025-01-01T00:00:00Z", runs: 3, last_run_at: null });
  serve({
    "GET /api/cases/u-1/conversations": { conversations: [conversation(7), conversation(6)], total: 3 },
    "GET /api/cases/u-1/conversations?before_id=6": { conversations: [conversation(5)], total: 3 },
    "GET /api/cases/u-1/ai-runs?conversation_id=7&limit=200": { runs: [runOf(12), runOf(11)], total: 3 },
    "GET /api/cases/u-1/ai-runs?conversation_id=7&limit=200&before_id=11": { runs: [runOf(10)], total: 3 },
    ...Object.fromEntries([10, 11, 12].map((id) => [`GET /api/cases/u-1/ai-runs/${id}`, runOf(id)])),
  });
  render(<AppProvider><AnalysisPage caseUuid="u-1" params={{ c: "7" }} /></AppProvider>);
  expect(await screen.findByText("The newest 2 of the 3 questions of this conversation are shown.")).toBeInTheDocument();
  expect(screen.queryByText("Question 10?")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Show earlier questions" }));
  expect(await screen.findByText("Question 10?")).toBeInTheDocument();
  expect(screen.getAllByText(/^Question \d+\?$/).map((q) => q.textContent)).toEqual(["Question 10?", "Question 11?", "Question 12?"]);
  expect(screen.queryByText(/questions of this conversation are shown/)).toBeNull();

  expect(screen.getByText("2 of 3 conversations shown, the newest first.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Show older conversations" }));
  expect(await screen.findByText("Talk 5")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Show older conversations" })).toBeNull();
});

it("asks for older conversations once when the button is pressed twice, and still says what it leaves out", async () => {
  const conversation = (id: number) => ({ id, title: `Talk ${id}`, created_at: "2025-01-01T00:00:00Z", runs: 3, last_run_at: null });
  const asked = serve({
    "GET /api/cases/u-1/conversations": { conversations: [conversation(7), conversation(6)], total: 4 },
    "GET /api/cases/u-1/conversations?before_id=6": { conversations: [conversation(5)], total: 4 },
  });
  const answers = globalThis.fetch;
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).includes("before_id")) await new Promise((resolve) => setTimeout(resolve, 150));   // a slow answer
    return answers(input, init);
  });
  render(<AppProvider><AnalysisPage caseUuid="u-1" params={{}} /></AppProvider>);
  await userEvent.dblClick(await screen.findByRole("button", { name: "Show older conversations" }));
  expect(await screen.findByText("Talk 5")).toBeInTheDocument();
  await new Promise((resolve) => setTimeout(resolve, 400));
  expect(screen.getAllByText(/^Talk \d$/).map((title) => title.textContent)).toEqual(["Talk 7", "Talk 6", "Talk 5"]);
  expect(asked.filter((key) => key.includes("before_id"))).toEqual(["GET /api/cases/u-1/conversations?before_id=6"]);
  // The fourth is not shown, and the page goes on saying so and offering it.
  expect(screen.getByText("3 of 4 conversations shown, the newest first.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Show older conversations" })).toBeEnabled();
});

it("does not leave a dataset standing as being read when its import ended between two answers", async () => {
  const dataset = (status: string) => ({ id: 1, name: "short.csv", status, withdrawn: false, record_count: 2, warning_count: 0,
    duplicate_count: 0, importer: "csv_generic", importer_version: "1", source_tool: "", source_tool_version: "",
    created_at: "2025-01-01T00:00:00Z", original_filename: "short.csv", evidence_number: null, source_file_id: 1 });
  const answers: Record<string, unknown> = {
    "GET /api/cases/u-1/datasets": { datasets: [dataset("ingesting")] },
    "GET /api/cases/u-1/jobs": { jobs: [], total: 0 },
    "GET /api/cases/u-1/sources": { sources: [], total: 0, next_before_id: null },
  };
  const asked = serve(answers);
  const plain = fetch;
  let times = 0;
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/datasets") && ++times > 1) {
      return new Response(JSON.stringify({ datasets: [dataset("complete")] }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    return plain(input, init);
  });
  render(<AppProvider><EvidencePage caseUuid="u-1" /></AppProvider>);
  const table = await screen.findByRole("table", { name: "Datasets" });
  expect(await within(table).findByText("complete")).toBeInTheDocument();
  expect(times).toBe(2);
  expect(asked.filter((key) => key.endsWith("/jobs"))).toHaveLength(1);
});

it("says when not every job is listed", async () => {
  const job = { id: 9, kind: "ingest", status: "complete", progress_current: 1, progress_total: 1, message: "", error: "",
    created_at: "2025-01-01T00:00:00Z", started_at: null, finished_at: null, active: false, params: {} };
  serve({ "GET /api/cases/u-1/jobs": { jobs: [job], total: 101 }, "GET /api/cases/u-1/sources": { sources: [], total: 0, next_before_id: null } });
  render(<AppProvider><EvidencePage caseUuid="u-1" /></AppProvider>);
  expect(await screen.findByText("The newest 1 of 101 are listed.")).toBeInTheDocument();
});

it("names the files that cannot be told apart when a case was deleted", async () => {
  serve({ "DELETE /api/cases/u-1": { deleted: "u-1", exports_remaining: ["A_1_aa.zip"], exports_uncertain: ["A_1_old.zip"] } });
  const Said = () => <div role="status">{useApp().toasts.map((toast) => toast.text)}</div>;
  render(<AppProvider><CasesPage /><Said /></AppProvider>);
  await userEvent.click((await screen.findAllByRole("button", { name: /Delete/ }))[0]);
  const dialog = await screen.findByRole("dialog");
  await userEvent.type(within(dialog).getByRole("textbox"), "A/1");
  await userEvent.click(within(dialog).getByRole("button", { name: "Delete case permanently" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  const said = screen.getByRole("status");
  expect(said).toHaveTextContent("1 file(s) exported from it");
  expect(said).toHaveTextContent("1 older file(s) there may be of this case or of another one");
  expect(said).toHaveTextContent("look at them before removing any: A_1_old.zip");
});

it("shows the older source files when they are asked for", async () => {
  const source = (id: number) => ({ id, original_filename: `f${id}.csv`, size_bytes: 1, sha256: "a".repeat(64),
    detected_format: "csv", registered_at: "2025-01-01T00:00:00Z", datasets: [] });
  const asked = serve({
    "GET /api/cases/u-1/sources": { sources: [source(3), source(2)], total: 3, next_before_id: 2 },
    "GET /api/cases/u-1/sources?before_id=2": { sources: [source(1)], total: 3, next_before_id: null },
  });
  render(<AppProvider><EvidencePage caseUuid="u-1" /></AppProvider>);
  const table = await screen.findByRole("table", { name: "Source files" });
  await within(table).findByText("f3.csv");
  expect(within(table).queryByText("f1.csv")).toBeNull();
  expect(screen.getByText("The newest 2 of 3 source files.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Show older ones" }));
  await within(table).findByText("f1.csv");
  expect(within(table).getAllByText(/^f\d\.csv$/)).toHaveLength(3);
  expect(screen.queryByRole("button", { name: "Show older ones" })).toBeNull();
  expect(asked).toContain("GET /api/cases/u-1/sources?before_id=2");
  // Nothing is left to embed but what is withdrawn.
  expect(await screen.findByText(/3 passage\(s\) belong to withdrawn datasets/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Build embeddings" })).toBeDisabled();
});

it("counts the case's records again when an import ended with no job seen running", async () => {
  // What a short import does: the case is asked while nothing is stored yet, and the datasets
  // and the jobs are answered when everything is. No job was ever seen running.
  const dataset = { id: 1, source_file_id: 1, evidence_item_id: null, name: "messages.csv", importer: "csv_generic",
    importer_version: "1", source_tool: "", source_tool_version: "", status: "ingesting", withdrawn: false,
    withdrawn_reason: "", record_count: 0, warning_count: 0, duplicate_count: 0, created_at: "2025-01-01T00:00:00Z",
    options: {}, mapping: {} };
  let datasetsAsked = 0;
  let caseAsked = 0;
  const asked = serve({});
  const answer = (body: unknown) =>
    new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  const plain = globalThis.fetch;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${String(input)}`;
    if (key === "GET /api/cases/u-1/datasets") {
      asked.push(key);
      datasetsAsked += 1;
      // Being read at first; complete from the second answer on.
      return answer({ datasets: [datasetsAsked === 1 ? dataset : { ...dataset, status: "complete", record_count: 32 }] });
    }
    if (key === "GET /api/cases/u-1") {
      asked.push(key);
      caseAsked += 1;
      // Asked twice before the import had stored anything (the page's first look, and the one
      // that goes with the second look at the datasets); what is stored is counted from then on.
      return answer({ ...CASE, counts: { ...CASE.counts, datasets: 1, artifacts: caseAsked <= 2 ? 0 : 32 } });
    }
    return plain(input, init);
  }));
  const Counted = () => <div role="status">{useApp().currentCase?.counts.artifacts ?? "none"} records</div>;
  render(<AppProvider><EvidencePage caseUuid="u-1" /><Counted /></AppProvider>);
  expect(await screen.findByText("complete")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("32 records"));
});
