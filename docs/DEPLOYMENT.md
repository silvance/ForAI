# Deployment and configuration

## Supported arrangement (Phase 1)

One examiner, one workstation. The workbench backend, the browser and Ollama all run on
the same machine and talk over loopback:

```
browser ──127.0.0.1:8765──▶ ForAI backend ──127.0.0.1:11434──▶ Ollama
                               │
                               └── data_dir (case databases, vectors, staged sources)
```

There is no login in this version. The protection is that nothing listens on a network
interface, plus Host/Origin checks that stop other web pages in the same browser from
driving the API. Anyone who can log on to the workstation as the same Windows user can
open every case; rely on operating-system accounts and disk encryption for that.

## Configuration file

`forai.toml` (see `forai.example.toml`) is read at start-up from the path given with
`--config`, else from `FORAI_CONFIG`, else from the working directory. Each key can also
be set as an environment variable `FORAI_<KEY>` (lists separated by `;` on Windows, `:`
elsewhere). Environment beats file.

| Key | Default | Meaning |
| --- | --- | --- |
| `data_dir` | `forai-data` | registry, case folders, exports, temporary uploads |
| `host` | `127.0.0.1` | listen address. Anything else prints a warning: there is no authentication |
| `port` | `8765` | listen port |
| `allowed_hosts` | `127.0.0.1`, `localhost`, `[::1]` | accepted `Host` header names |
| `allow_lan_inference` | `false` | permit an inference endpoint on a private network address |
| `allow_public_inference` | `false` | permit an endpoint on a public address. Leave off |
| `import_roots` | *(empty)* | folders from which large files may be imported by path |
| `max_concurrent_jobs` | `2` | simultaneous ingestion/indexing jobs |
| `max_upload_bytes` | 64 GiB | largest browser upload |
| `extra_importer_modules` | *(empty)* | additional importer modules to load |

These are deliberately **not** editable from the UI: a change to where data may be sent
or read from should require access to the machine's configuration, not a click.

Settings that *are* in the UI (stored in `registry.db`, every change audited): examiner
name/ID/organisation, provider type, endpoint address (checked against the policy above),
chat model, embedding model, context window, maximum output tokens, temperature, seed,
thinking on/off, keep-alive, timeouts, embedding batch size, optional embedding prefixes,
number of passages retrieved, conversation turns replayed.

Nothing about the model, the server address or the hardware is compiled in.

## Data directory layout

```
data_dir/
  registry.db                 list of cases, settings, workbench-level audit log
  cases/<case-uuid>/
    case.db                   everything about one case (SQLite, WAL)
    sources/                  staged copies of uploaded source files (read-only use)
    vectors/                  embedding matrices (*.f32)
  exports/                    case archives produced by "Export"
  tmp/                        uploads in progress
```

* A case is self-contained in its folder; export produces a zip with a manifest of
  SHA-256 hashes that another installation can import and verify.
* Put `data_dir` on local NVMe storage. Do not put it on a network share: SQLite's
  locking is not reliable there.
* Exclude `data_dir` from cloud-sync and from any backup product that uploads off-site,
  and from real-time antivirus scanning if your policy allows (it slows ingestion).
* Back up by exporting cases, or by copying the folder **while the workbench is stopped**.

## Inference endpoint policy

| Endpoint address | Default | To allow |
| --- | --- | --- |
| loopback (`127.0.0.1`, `::1`, `localhost`) | allowed | — |
| private network (10/8, 172.16/12, 192.168/16, fc00::/7, link-local) | refused | `allow_lan_inference = true` |
| anything else | refused | `allow_public_inference = true` (do not) |

A host name is resolved when the setting is saved and when a request is built; if any of
its addresses falls in a refused class the endpoint is refused. Prefer literal IP
addresses for inference servers so that the address checked is the address used.

Independently of the address, a model that the Ollama server reports as served from a
remote host (`remote_host` / `remote_model` in its model list — Ollama's cloud models) is
listed as not selectable and refused at run time.

The backend never uses proxy settings from the environment for inference traffic.

## Ollama

Verified against the Ollama REST documentation (not against a running server — see
`KNOWN_LIMITATIONS.md`):

| Used for | Endpoint | Notes |
| --- | --- | --- |
| connection test | `GET /api/version` | |
| model discovery | `GET /api/tags` | name, digest, size, family, quantisation, remote markers |
| model details | `POST /api/show` | capabilities, trained context length, embedding length |
| loaded models | `GET /api/ps` | shown in the status bar |
| chat | `POST /api/chat` | streaming NDJSON; `options.num_ctx`, `num_predict`, `temperature`, `seed`; `keep_alive`; optional `think`; `format` (JSON schema) for structured output |
| embeddings | `POST /api/embed` | batched `input` list |

Things to know:

* **Context window.** Ollama's default context is small on GPUs with less than 24 GiB of
  memory. The workbench therefore sends `num_ctx` with every request (Settings → Context
  window, default 8192). A larger window needs more memory; if the model no longer fits
  on the GPU it runs partly on CPU and becomes much slower. Find the setting that fits the
  RTX 3060 with `ollama ps` (look at the CPU/GPU split) and the smoke script.
* **Do not expose Ollama.** Leave `OLLAMA_HOST` unset so it binds to loopback. The
  workbench never needs `OLLAMA_ORIGINS`.
* **Disable cloud features**: `OLLAMA_NO_CLOUD=1` (or `"disable_ollama_cloud": true` in
  `~/.ollama/server.json`).
* **Model identity.** The digest reported by `/api/tags` is recorded with every AI run and
  every embedding index. If a model tag is updated, its digest changes; embeddings made
  with the old digest are kept but no longer used, and indexing must be run again.
* Cancelling in the UI closes the HTTP stream to Ollama, which stops generation.

### OpenAI-compatible servers

A local server that speaks `/v1/models`, `/v1/chat/completions` (SSE) and
`/v1/embeddings` can be used by choosing provider "OpenAI-compatible". Such servers do
not report model digests, so runs record the model name only, and the context window is
whatever the server was started with. The same address policy applies; this option does
not make cloud APIs usable.

## Future: inference server on an isolated forensic LAN

Not supported yet, but the design leaves room for it:

1. On the inference server (for example an Apple Silicon machine), run Ollama bound to
   its LAN address and restrict access with the host firewall to the workstations'
   addresses. Ollama has no authentication of its own.
2. On each workstation set `allow_lan_inference = true` and enter the server's IP address
   in Settings → Inference.
3. Case data (prompts containing evidence text) then crosses that LAN unencrypted unless
   a TLS-terminating proxy is placed in front of Ollama. Only do this on a physically
   isolated network.

Several workstations sharing one inference server is therefore a configuration matter.
Several examiners sharing one *case* needs authentication, authorisation and a
multi-user data layer; that is Phase 4 work and nothing in Phase 1 pretends otherwise.

## Running as a service

Not provided. Run it in the examiner's session with the launch script; stop it by closing
the console window. Jobs that were running are marked interrupted at the next start and
can be resumed from their last checkpoint.
