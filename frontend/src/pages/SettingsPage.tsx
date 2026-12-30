import { useEffect, useState, type FormEvent } from "react";

import { get, post, put } from "../api/client";
import type { ExaminerProfile, InferenceSettings, ModelInfo } from "../api/types";
import { ErrorNote, Note } from "../components/common";
import { Icon } from "../components/Icon";
import { ModelGuide } from "../components/ModelGuide";
import { WayToModelServer } from "../components/WayToModelServer";
import { formatBytes } from "../lib/format";
import { startedHere } from "../lib/startedHere";
import type { ThemeChoice } from "../lib/theme";
import { AccountsAdmin, announceWorkbenchLogChanged, OwnAccount } from "../components/Accounts";
import { useApp } from "../state/app";
import { useSession } from "../state/session";

interface SettingsPayload {
  examiner: ExaminerProfile;
  inference: InferenceSettings;
}

interface TestResult {
  ok: boolean;
  version: string;
  detail: string;
  network: string;
  base_url: string;
  models: number;
  remote_models: number;
  model_list?: ModelInfo[];
}

function ExaminerForm({ initial, onSaved }: { initial: ExaminerProfile; onSaved: () => void }) {
  const [name, setName] = useState(initial.name);
  const [examinerId, setExaminerId] = useState(initial.examiner_id);
  const [organization, setOrganization] = useState(initial.organization);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setSaved(false);
    try {
      await put("/api/settings/examiner", {
        name: name.trim(),
        examiner_id: examinerId.trim(),
        organization: organization.trim(),
      });
      setError(null);
      setSaved(true);
      onSaved();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="stack" onSubmit={submit} aria-label="Examiner profile">
      <ErrorNote error={error} />
      <div className="form-grid">
        <div className="field">
          <label htmlFor="examiner-name">Examiner name</label>
          <input id="examiner-name" type="text" required value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="examiner-id">Examiner ID / badge</label>
          <input
            id="examiner-id"
            type="text"
            required
            value={examinerId}
            onChange={(e) => setExaminerId(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="examiner-org">Organization</label>
          <input
            id="examiner-org"
            type="text"
            value={organization}
            onChange={(e) => setOrganization(e.target.value)}
          />
        </div>
      </div>
      <div className="row">
        <button type="submit" className="btn primary" disabled={busy || !name.trim() || !examinerId.trim()}>
          Save examiner profile
        </button>
        {saved ? <span className="badge ok">saved</span> : null}
        <span className="faint">
          Recorded with every audit entry, case, import and AI run. This is a local profile, not a login.
        </span>
      </div>
    </form>
  );
}

function modelLabel(model: ModelInfo): string {
  const parts = [model.name];
  const detail = [model.parameter_size, model.quantization, model.size ? formatBytes(model.size) : ""].filter(Boolean);
  if (detail.length) parts.push(`(${detail.join(", ")})`);
  if (model.remote) parts.push("— remote, not permitted");
  return parts.join(" ");
}

function InferenceForm({ initial, onSaved }: { initial: InferenceSettings; onSaved: () => void }) {
  const [form, setForm] = useState<InferenceSettings>(initial);
  const [savedEndpoint, setSavedEndpoint] = useState({ provider: initial.provider, base_url: initial.base_url });
  const [apiKey, setApiKey] = useState("");
  const [apiKeySet, setApiKeySet] = useState(Boolean(initial.api_key_set));
  const [models, setModels] = useState<ModelInfo[] | null>(null);
  const [modelsNote, setModelsNote] = useState("");
  const [modelsError, setModelsError] = useState<unknown>(null);
  const [test, setTest] = useState<TestResult | null>(null);
  const [modelsListedFor, setModelsListedFor] = useState<{ provider: string; base_url: string } | null>(null);
  const [testError, setTestError] = useState<unknown>(null);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);

  const set = <K extends keyof InferenceSettings>(key: K, value: InferenceSettings[K]) => {
    setSaved(false);
    setForm((current) => ({ ...current, [key]: value }));
  };
  const num = (value: string, fallback: number) => {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : fallback;
  };
  const endpointDirty = form.provider !== savedEndpoint.provider || form.base_url.trim() !== savedEndpoint.base_url;
  const listedForForm =
    modelsListedFor !== null &&
    modelsListedFor.provider === form.provider &&
    modelsListedFor.base_url === form.base_url.trim();

  const loadModels = async () => {
    setBusy("models");
    try {
      const data = await get<{ models: ModelInfo[]; note: string }>("/api/inference/models");
      setModels(data.models);
      setModelsNote(data.note);
      setModelsError(null);
    } catch (err) {
      setModels(null);
      setModelsError(err);
    } finally {
      setBusy(null);
    }
  };

  useEffect(() => {
    void loadModels();
  }, []);

  const runTest = async () => {
    setBusy("test");
    setTest(null);
    try {
      const result = await post<TestResult>("/api/inference/test", {
        provider: form.provider,
        base_url: form.base_url.trim(),
      });
      setTest(result);
      setTestError(null);
      // A successful test of a not-yet-saved endpoint lists its models, so that endpoint
      // and models can be chosen and saved together.
      if (result.ok && result.model_list) {
        setModels(result.model_list);
        setModelsListedFor({ provider: form.provider, base_url: form.base_url.trim() });
        setModelsError(null);
      }
    } catch (err) {
      setTestError(err);
    } finally {
      setBusy(null);
    }
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy("save");
    setSaved(false);
    try {
      const { api_key_set: _ignored, ...rest } = form;
      void _ignored;
      const result = await put<InferenceSettings>("/api/settings/inference", {
        ...rest,
        base_url: form.base_url.trim(),
        api_key: apiKey === "" ? null : apiKey,
      });
      setForm(result);
      setSavedEndpoint({ provider: result.provider, base_url: result.base_url });
      setApiKeySet(Boolean(result.api_key_set));
      setApiKey("");
      setError(null);
      setSaved(true);
      onSaved();
      void loadModels();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  };

  const chatOptions = models ?? [];
  const known = (name: string) => chatOptions.some((model) => model.name === name);
  const isEmbedding = (model: ModelInfo) =>
    model.capabilities.includes("embedding") || (model.embedding_length !== null && !model.capabilities.includes("completion"));

  return (
    <form className="stack" onSubmit={submit} aria-label="Inference settings">
      <ErrorNote error={error} />
      <div className="form-grid">
        <div className="field">
          <label htmlFor="inf-provider">Provider</label>
          <select
            id="inf-provider"
            value={form.provider}
            onChange={(e) => set("provider", e.target.value as InferenceSettings["provider"])}
          >
            <option value="ollama">Ollama</option>
            <option value="openai_compatible">OpenAI-compatible local server</option>
          </select>
        </div>
        <div className="field" style={{ gridColumn: "span 2" }}>
          <label htmlFor="inf-url">Base URL</label>
          <div className="row">
            <input
              id="inf-url"
              type="text"
              className="mono"
              style={{ flex: 1 }}
              value={form.base_url}
              onChange={(e) => set("base_url", e.target.value)}
              spellCheck={false}
            />
            <button type="button" className="btn" disabled={busy !== null} onClick={() => void runTest()}>
              {busy === "test" ? "Testing…" : "Test connection"}
            </button>
          </div>
          <span className="hint">
            Only endpoints permitted by the workstation policy are accepted (loopback by default). Cloud
            providers are refused.
          </span>
        </div>
        <div className="field">
          <label htmlFor="inf-key">API key (optional)</label>
          <input
            id="inf-key"
            type="password"
            autoComplete="off"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            placeholder={apiKeySet ? "•••••• stored — type to replace" : "none stored"}
          />
          <span className="hint">Write-only. The stored key is never shown again. Leave empty to keep it.</span>
        </div>
      </div>

      <ErrorNote error={testError} />
      {test ? (
        <Note kind={test.ok ? "ok" : "error"}>
          {test.ok ? "Connected" : "Not reachable"} — <span className="mono">{test.base_url}</span> ({test.network})
          {test.version ? `, server version ${test.version}` : ""}
          {test.ok ? `, ${test.models} model(s)` : ""}
          {test.remote_models ? `, ${test.remote_models} remote model(s) that cannot be selected` : ""}
          {test.detail ? ` — ${test.detail}` : ""}. Nothing was saved by this test.
        </Note>
      ) : null}

      <div className="row wrap">
        <h3>Models</h3>
        <button type="button" className="btn small" disabled={busy !== null || endpointDirty} onClick={() => void loadModels()}>
          <Icon name="refresh" /> {busy === "models" ? "Loading…" : "Refresh model list"}
        </button>
        {endpointDirty && listedForForm && models ? (
          <span className="faint">{models.length} model(s) found on the tested endpoint (not saved yet).</span>
        ) : endpointDirty ? (
          <span className="faint">Test the connection to list the models on this endpoint.</span>
        ) : models ? (
          <span className="faint">{models.length} model(s) found on the saved endpoint.</span>
        ) : null}
      </div>
      {modelsError ? (
        <Note kind="warn">
          The model list could not be loaded ({(modelsError as Error).message}). You can still type model names.
        </Note>
      ) : null}
      {modelsNote && (models ?? []).some((model) => model.remote) ? <Note kind="info">{modelsNote}</Note> : null}

      <div className="form-grid">
        <div className="field">
          <label htmlFor="inf-chat-model">Chat model</label>
          {models ? (
            <select id="inf-chat-model" value={form.chat_model} onChange={(e) => set("chat_model", e.target.value)}>
              <option value="">— not selected —</option>
              {form.chat_model && !known(form.chat_model) ? (
                <option value={form.chat_model}>{form.chat_model} (not found on server)</option>
              ) : null}
              {chatOptions.map((model) => (
                <option key={model.name} value={model.name} disabled={model.remote || model.selectable === false}>
                  {modelLabel(model)}
                </option>
              ))}
            </select>
          ) : (
            <input
              id="inf-chat-model"
              type="text"
              className="mono"
              value={form.chat_model}
              onChange={(e) => set("chat_model", e.target.value)}
            />
          )}
          <span className="hint">Used for evidence-grounded answers.</span>
        </div>
        <div className="field">
          <label htmlFor="inf-embed-model">Embedding model</label>
          {models ? (
            <select
              id="inf-embed-model"
              value={form.embedding_model}
              onChange={(e) => set("embedding_model", e.target.value)}
            >
              <option value="">— not selected (semantic search off) —</option>
              {form.embedding_model && !known(form.embedding_model) ? (
                <option value={form.embedding_model}>{form.embedding_model} (not found on server)</option>
              ) : null}
              {chatOptions.map((model) => (
                <option key={model.name} value={model.name} disabled={model.remote || model.selectable === false}>
                  {modelLabel(model)}
                  {isEmbedding(model) ? " · embedding" : ""}
                </option>
              ))}
            </select>
          ) : (
            <input
              id="inf-embed-model"
              type="text"
              className="mono"
              value={form.embedding_model}
              onChange={(e) => set("embedding_model", e.target.value)}
            />
          )}
          <span className="hint">
            Separate from the chat model. Changing it requires re-building embeddings for each case.
          </span>
        </div>
        <div className="field">
          <label htmlFor="inf-vision-model">Model for pictures</label>
          {models ? (
            <select
              id="inf-vision-model"
              value={form.vision_model ?? ""}
              disabled={form.provider !== "ollama"}
              onChange={(e) => set("vision_model", e.target.value)}
            >
              <option value="">— not selected (pictures are not given to a model) —</option>
              {form.vision_model && !known(form.vision_model) ? (
                <option value={form.vision_model}>{form.vision_model} (not found on server)</option>
              ) : null}
              {chatOptions.map((model) => (
                <option
                  key={model.name}
                  value={model.name}
                  disabled={model.remote || model.selectable === false || !model.capabilities.includes("vision")}
                >
                  {modelLabel(model)}
                  {model.capabilities.includes("vision") ? " · takes pictures" : ""}
                </option>
              ))}
            </select>
          ) : (
            <input
              id="inf-vision-model"
              type="text"
              className="mono"
              value={form.vision_model ?? ""}
              disabled={form.provider !== "ollama"}
              onChange={(e) => set("vision_model", e.target.value)}
            />
          )}
          <span className="hint">
            Only a model that the endpoint reports as taking pictures can be chosen, and only on an Ollama endpoint. A
            picture is never sent to another model.
          </span>
        </div>
      </div>

      <ModelGuide form={form} models={models} />

      <h3>Generation</h3>
      <div className="form-grid">
        <div className="field">
          <label htmlFor="inf-ctx">Context window (tokens)</label>
          <input
            id="inf-ctx"
            type="number"
            min={1024}
            max={1048576}
            step={1024}
            value={form.num_ctx}
            onChange={(e) => set("num_ctx", num(e.target.value, form.num_ctx))}
          />
        </div>
        <div className="field">
          <label htmlFor="inf-max-out">Max output tokens</label>
          <input
            id="inf-max-out"
            type="number"
            min={64}
            max={65536}
            value={form.max_output_tokens}
            onChange={(e) => set("max_output_tokens", num(e.target.value, form.max_output_tokens))}
          />
        </div>
        <div className="field">
          <label htmlFor="inf-temp">Temperature</label>
          <input
            id="inf-temp"
            type="number"
            min={0}
            max={2}
            step={0.05}
            value={form.temperature}
            onChange={(e) => set("temperature", num(e.target.value, form.temperature))}
          />
        </div>
        <div className="field">
          <label htmlFor="inf-seed">Seed</label>
          <input
            id="inf-seed"
            type="number"
            value={form.seed ?? ""}
            placeholder="random"
            onChange={(e) => set("seed", e.target.value === "" ? null : Math.trunc(num(e.target.value, 0)))}
          />
          <span className="hint">A fixed seed makes answers more repeatable. Empty = random.</span>
        </div>
        <div className="field">
          <label htmlFor="inf-think">Model reasoning (“thinking”)</label>
          <select
            id="inf-think"
            value={form.think === null ? "default" : form.think ? "on" : "off"}
            onChange={(e) => set("think", e.target.value === "default" ? null : e.target.value === "on")}
          >
            <option value="default">Model default</option>
            <option value="on">On</option>
            <option value="off">Off</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="inf-keep">Keep model loaded</label>
          <input
            id="inf-keep"
            type="text"
            className="mono"
            value={form.keep_alive}
            onChange={(e) => set("keep_alive", e.target.value)}
          />
          <span className="hint">e.g. 10m, 1h, 0 (unload immediately)</span>
        </div>
        <div className="field">
          <label htmlFor="inf-connect">Connect timeout (s)</label>
          <input
            id="inf-connect"
            type="number"
            min={1}
            value={form.connect_timeout_s}
            onChange={(e) => set("connect_timeout_s", num(e.target.value, form.connect_timeout_s))}
          />
        </div>
        <div className="field">
          <label htmlFor="inf-request">Request timeout (s)</label>
          <input
            id="inf-request"
            type="number"
            min={1}
            value={form.request_timeout_s}
            onChange={(e) => set("request_timeout_s", num(e.target.value, form.request_timeout_s))}
          />
        </div>
        <div className="field">
          <label htmlFor="inf-wait">Wait for the model server in a job (s)</label>
          <input
            id="inf-wait"
            type="number"
            min={0}
            max={3600}
            value={form.wait_for_server_s}
            onChange={(e) => set("wait_for_server_s", num(e.target.value, form.wait_for_server_s))}
          />
          <span className="hint">
            how long a job waits when the server cannot be asked (away, restarting, busy) before the request
            counts as failed; 0: not at all
          </span>
        </div>
      </div>

      <h3>Retrieval and embeddings</h3>
      <div className="form-grid">
        <div className="field">
          <label htmlFor="inf-topk">Passages per question (top-k)</label>
          <input
            id="inf-topk"
            type="number"
            min={1}
            max={50}
            value={form.retrieval_top_k}
            onChange={(e) => set("retrieval_top_k", num(e.target.value, form.retrieval_top_k))}
          />
        </div>
        <div className="field">
          <label htmlFor="inf-history">Earlier turns sent to the model</label>
          <input
            id="inf-history"
            type="number"
            min={0}
            max={10}
            value={form.history_turns}
            onChange={(e) => set("history_turns", num(e.target.value, form.history_turns))}
          />
        </div>
        <div className="field">
          <label htmlFor="inf-concurrent">Answers generated at the same time</label>
          <input
            id="inf-concurrent"
            type="number"
            min={1}
            max={16}
            value={form.max_concurrent_generations}
            onChange={(e) => set("max_concurrent_generations", num(e.target.value, form.max_concurrent_generations))}
          />
          <span className="hint">Further questions are refused until one finishes. Keep low on one GPU.</span>
        </div>
        <div className="field">
          <label htmlFor="inf-batch">Embedding batch size</label>
          <input
            id="inf-batch"
            type="number"
            min={1}
            max={512}
            value={form.embed_batch_size}
            onChange={(e) => set("embed_batch_size", num(e.target.value, form.embed_batch_size))}
          />
        </div>
        <div className="field">
          <label htmlFor="inf-doc-prefix">Embedding prefix for passages</label>
          <input
            id="inf-doc-prefix"
            type="text"
            className="mono"
            value={form.embed_document_prefix}
            onChange={(e) => set("embed_document_prefix", e.target.value)}
          />
          <span className="hint">Some embedding models expect one, e.g. “search_document: ”.</span>
        </div>
        <div className="field">
          <label htmlFor="inf-query-prefix">Embedding prefix for queries</label>
          <input
            id="inf-query-prefix"
            type="text"
            className="mono"
            value={form.embed_query_prefix}
            onChange={(e) => set("embed_query_prefix", e.target.value)}
          />
        </div>
      </div>

      <div className="row">
        <button type="submit" className="btn primary" disabled={busy !== null}>
          {busy === "save" ? "Saving…" : "Save inference settings"}
        </button>
        {saved ? <span className="badge ok">saved</span> : null}
      </div>
    </form>
  );
}

export function SettingsPage() {
  const app = useApp();
  const session = useSession();
  const [settings, setSettings] = useState<SettingsPayload | null>(null);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    get<SettingsPayload>("/api/settings")
      .then(setSettings)
      .catch(setError);
  }, []);

  const inferenceSaved = () => {
    void app.refreshStatus();
    announceWorkbenchLogChanged();
  };
  const policy = app.status?.policy;
  const ollama = startedHere(policy?.start_ollama, app.status?.inference.started_here);
  const themes: { value: ThemeChoice; label: string }[] = [
    { value: "system", label: "System" },
    { value: "light", label: "Light" },
    { value: "dark", label: "Dark" },
  ];

  return (
    <div className="page">
      <div className="page-head">
        <h1>Settings</h1>
      </div>
      <div className="stack" style={{ maxWidth: 1100 }}>
        <ErrorNote error={error} />

        <section className="panel">
          <header>
            <h2>{session.accounts ? "Your account" : "Examiner profile"}</h2>
            {app.status && !app.status.examiner_set ? <span className="badge warn">required</span> : null}
          </header>
          <div className="body">
            {session.accounts ? (
              <OwnAccount />
            ) : settings ? (
              <ExaminerForm initial={settings.examiner} onSaved={() => void app.refreshStatus()} />
            ) : (
              <span className="muted">Loading…</span>
            )}
          </div>
        </section>

        {session.accounts && session.administrator ? (
          <section className="panel">
            <header>
              <h2>Accounts</h2>
            </header>
            <div className="body">
              <AccountsAdmin />
            </div>
          </section>
        ) : null}

        <section className="panel">
          <header>
            <h2>Inference server</h2>
            {app.status ? (
              <span className={`badge ${app.status.inference.ok ? "ok" : "danger"}`}>
                {app.status.inference.ok ? "connected" : "offline"}
              </span>
            ) : null}
          </header>
          <div className="body">
            {settings && !session.administrator ? (
              // The server refuses a change from anyone else; the fields are shown, not offered.
              <fieldset className="plain" disabled aria-label="Inference settings (read-only)">
                <Note kind="info">Only an administrator changes the model settings. They are shown here as they are.</Note>
                <InferenceForm initial={settings.inference} onSaved={() => undefined} />
              </fieldset>
            ) : settings ? (
              <InferenceForm initial={settings.inference} onSaved={inferenceSaved} />
            ) : (
              <span className="muted">Loading…</span>
            )}
          </div>
        </section>

        <section className="panel" aria-labelledby="policy-heading">
          <header>
            <h2 id="policy-heading">Workstation policy (read-only)</h2>
          </header>
          <div className="body">
            {policy && app.status ? (
              <>
                <div className="kv">
                  <div className="k">Application listens on</div>
                  <div className="v mono">{policy.bind_host}</div>
                  <div className="k">Accounts</div>
                  <div className="v">
                    {session.accounts
                      ? `on: examiners sign in${session.encrypted ? ", over HTTPS" : " (no HTTPS: this machine only)"}`
                      : "off: one examiner, on this machine"}
                  </div>
                  <div className="k">Inference on the local network</div>
                  <div className="v">{policy.allow_lan_inference ? "allowed" : "not allowed (loopback only)"}</div>
                  <div className="k">Inference on public addresses</div>
                  <div className="v">{policy.allow_public_inference ? "allowed" : "not allowed"}</div>
                  <WayToModelServer
                    encrypted={app.status.inference.encrypted}
                    network={app.status.inference.network}
                    authority={policy.inference_ca}
                  />
                  <div className="k">Ollama started by the workbench</div>
                  <div className={ollama.warning ? "v way-open" : "v"}>{ollama.text}</div>
                  <div className="k">Import by file path</div>
                  <div className="v">
                    {policy.path_import_enabled ? (
                      <span className="mono">{policy.import_roots.join(", ")}</span>
                    ) : (
                      "disabled (no import folders configured)"
                    )}
                  </div>
                  <div className="k">Data directory</div>
                  <div className="v mono">{app.status.data_dir}</div>
                  <div className="k">Application version</div>
                  <div className="v mono">{app.status.version}</div>
                </div>
                <p className="muted" style={{ marginTop: 8 }}>
                  These values come from the configuration file on this workstation and cannot be changed from the
                  browser.
                </p>
              </>
            ) : (
              <span className="muted">Loading…</span>
            )}
          </div>
        </section>

        <section className="panel">
          <header>
            <h2>Appearance</h2>
          </header>
          <div className="body row">
            <span className="muted" id="theme-label">
              Theme
            </span>
            <div className="seg-toggle" role="group" aria-labelledby="theme-label">
              {themes.map((theme) => (
                <button
                  key={theme.value}
                  type="button"
                  className={`btn${app.theme === theme.value ? " active" : ""}`}
                  aria-pressed={app.theme === theme.value}
                  onClick={() => app.setTheme(theme.value)}
                >
                  {theme.label}
                </button>
              ))}
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
