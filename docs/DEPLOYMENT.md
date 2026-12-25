# Deployment and configuration

## Supported arrangements

Two: one examiner on one workstation (the default, described first), and several
examiners who use one running workbench from their own machines over a local network
(switched on in the configuration file, see "Use by several examiners over a local
network" below).

### One examiner, one workstation

One examiner, one workstation. The workbench backend, the browser and Ollama all run on
the same machine and talk over loopback:

```
browser ──127.0.0.1:8765──▶ ForAI backend ──127.0.0.1:11434──▶ Ollama
                               │
                               └── data_dir (case databases, vectors, staged sources)
```

There is no login in this arrangement. The protection is that nothing listens on a network
interface (the workbench refuses to start on any other address without accounts and
HTTPS), plus Host, Origin and request-header checks that stop other web pages in the
same browser from driving the API. Anyone who can log on to the workstation as the same
Windows user can open every case; rely on operating-system accounts and disk encryption
for that.

What has and has not been tried: the application, its tests, the offline bundle and the
launch scripts run on Linux and on a hosted Windows Server 2025 machine, with synthetic
data and a scripted fake inference server. A real Ollama server was run on Linux only
(one version, CPU, toy models and one small real model; see
`docs/KNOWN_LIMITATIONS.md`). It has **not** been run on a Windows 10/11 workstation,
with Ollama on Windows, or with any other real inference server. Treat what the sections
below say about Ollama on Windows as written from documentation, to be confirmed on the
target workstation.

After an installation, an update, or a change of Python, `scripts\validate-forai.bat` compares
what the installation gives for files with known contents with the right answers and writes a
record to sign. It starts a server of its own with a new data directory and default settings; it
does not read `forai.toml` or `data_dir`. See `docs/VALIDATION.md`.

## Configuration file

`forai.toml` (see `forai.example.toml`) is read at start-up from the path given with
`--config`, else from `FORAI_CONFIG`, else from the working directory. Each key can also
be set as an environment variable `FORAI_<KEY>` (lists separated by `;` on Windows, `:`
elsewhere). Environment beats file.

| Key | Default | Meaning |
| --- | --- | --- |
| `data_dir` | `forai-data` | registry, case folders, exports, temporary uploads |
| `host` | `127.0.0.1` | listen address. Any other than this machine itself is refused at the start unless `accounts` is on and a certificate and key are set |
| `port` | `8765` | listen port |
| `allowed_hosts` | `127.0.0.1`, `localhost`, `[::1]` | accepted `Host` header names |
| `accounts` | `false` | examiners sign in, and each acts under the examiner of their account ("Use by several examiners over a local network" below) |
| `tls_certificate`, `tls_key` | *(none)* | certificate and private key for HTTPS (PEM files, the key without a password); both or neither. They are loaded before the start, which is refused when they cannot be used |
| `session_idle_minutes` | `30` | with accounts: a session not used for this long ends (1 to 1440) |
| `session_hours` | `12` | with accounts: any session ends after this long (1 to 168) |
| `allow_lan_inference` | `false` | permit an inference endpoint on a private network address |
| `allow_public_inference` | `false` | permit an endpoint on a public address. Leave off |
| `import_roots` | *(empty)* | folders from which large files may be imported by path |
| `max_concurrent_jobs` | `2` | simultaneous ingestion/indexing jobs |
| `import_cache_mb` | `256` | memory, in MiB, an import may use to keep pages of the case database at hand. Used as needed, not reserved. `0` leaves SQLite's own default of about 2 MB. `scripts/measure_import.py --compare-cache` shows what it changes on a given machine; on the machines it was tried on (Linux, and a hosted Windows Server at 120,000 records) it changed nothing measurable |
| `import_wal_mb` | `256` | how large the write-ahead log of a case database may grow during an import before it is moved into the database, in MiB of disk space beside the case. `0` leaves SQLite's own default of about 4 MB, with which every batch of an import also flushed the database to the disk: on the Windows machine measured that was nine tenths of an import's time (120,000 records: 180 s with `0`, 43 s with `256`). The log is moved when the import ends. `scripts/measure_import.py --compare-wal` shows what it changes on a given machine |
| `max_upload_bytes` | 64 GiB | largest browser upload (source file or case archive) |
| `frontend_dist` | `frontend/dist` beside `backend/` | folder holding the built user interface; without it the API runs alone |
| `extra_importer_modules` | *(empty)* | additional importer modules to load |

`import_roots` empty means import by path is disabled. A path is checked against the
roots when a file is registered and again every time it is read; network (UNC) and device
paths are refused.

These are deliberately **not** editable from the UI: a change to where data may be sent
or read from should require access to the machine's configuration, not a click.

Settings that *are* in the UI (stored in `registry.db`, every change audited): examiner
name/ID/organisation, provider type, endpoint address (checked against the policy above),
chat model, embedding model, context window, maximum output tokens, temperature, seed,
thinking on/off, keep-alive, timeouts, embedding batch size, optional embedding prefixes,
number of passages retrieved, earlier conversation turns included as context, and the
number of answers that may be generated at the same time (`max_concurrent_generations`,
default 2; a further request is refused until one finishes or is cancelled).

When inference settings are saved, the endpoint address is checked against the policy
and, if the endpoint answers, the chosen models are looked up: a model the endpoint does
not offer, or one it serves from a remote host, is refused. If the endpoint cannot be
reached the choice is saved and checked before each use. A stored API key is kept only
while provider type and endpoint address are unchanged.

Nothing about the model, the server address or the hardware is compiled in.

## Data directory layout

```
data_dir/
  registry.db                 list of cases, settings, workbench-level audit log
  forai.lock                  locked while the application runs (see below)
  cases/<case-uuid>/
    case.db                   everything about one case (SQLite, WAL)
    sources/<sha256>/<name>   staged copies of source files, marked read-only
    vectors/index_<id>.f32    embedding matrices
  exports/                    case archives produced by "Export":
                              <case number>_<UTC time>_<6 hex digits>.forai-case.zip
  tmp/                        uploads and archives while they are received and checked
```

* **One application per data directory.** The application locks `forai.lock` when it
  starts and a second one pointed at the same `data_dir` refuses to start ("already
  running"). The lock is an operating-system file lock: it goes away with the process,
  so a leftover `forai.lock` file never blocks a start and can be ignored.
* A case is self-contained in its folder, except for source files that were registered
  by path without copying: those stay where they were, and only their path, size and
  hash are in the case. Export produces a zip with a manifest of SHA-256 hashes that
  another installation can import and check. The archive holds the database and only the
  files the database refers to; sources registered by path are **not** in it and are
  listed in the manifest (`external_sources`) and in the export's warnings.
* Export archives are not removed when a case is deleted. The delete response lists the
  archives of that case still in `exports/`; remove them by hand if they must go.
* A case database written by an older version is brought up to date when it is opened.
  One written by a newer version is refused.
* Put `data_dir` on local NVMe storage. Do not put it on a network share: SQLite's
  locking is not reliable there.
* Exclude `data_dir` from cloud-sync and from any backup product that uploads off-site,
  and from real-time antivirus scanning if your policy allows (it slows ingestion).
* Back up by exporting cases, or by copying the folder **while the workbench is stopped**.

## Inference endpoint policy

| Endpoint address | Default | To allow |
| --- | --- | --- |
| loopback (`127.0.0.1`, `[::1]`, `localhost`) | allowed | — |
| private network (10/8, 172.16/12, 192.168/16, fc00::/7, link-local) | refused | `allow_lan_inference = true` |
| anything else | refused | `allow_public_inference = true` (do not) |

The endpoint must be given as an IP address (`http://127.0.0.1:11434`,
`http://192.168.10.5:11434`). Host names are refused, because a name that is checked now
could resolve to a different address when the connection is made. The one exception is
`localhost`, which is accepted only while it resolves to loopback addresses on this
machine. The address must start with `http://` or `https://` and must not contain a user
name, password, query or fragment.

Independently of the address, a model that the endpoint reports as served from a remote
host (`remote_host` / `remote_model` in Ollama's model list, or a `cloud` / `-cloud` tag
— Ollama's cloud models) is listed as not selectable and refused when it is chosen and
again before each run. This applies to both provider types: with "OpenAI-compatible"
selected the workbench also asks the endpoint's `/api/tags`, so pointing that provider at
an Ollama server does not get round the refusal.

The backend never uses proxy settings from the environment for inference traffic and
does not follow HTTP redirects from the endpoint.

## Ollama

Written from the Ollama REST documentation and run against one real server: Ollama
0.40.25 on Linux, on a CPU, with toy models that have random weights and with one small
real chat model and one small real embedding model. That shows how the API behaves and
gives a first look at a real model; nothing here has been run with a model of the size
intended for casework or on a GPU (see `KNOWN_LIMITATIONS.md`, "What was run against a
real server"). Run
`scripts/smoke_ollama.py` on the target workstation, with the models you will use, before
relying on any of this:

| Used for | Endpoint | Notes |
| --- | --- | --- |
| connection test | `GET /api/version` | |
| model discovery | `GET /api/tags` | name, digest, size, family, quantisation, remote markers; capabilities and context length where the server lists them |
| model details | `POST /api/show` | capabilities, trained context length, embedding length |
| loaded models | `GET /api/ps` | shown on the dashboard |
| chat | `POST /api/chat` | streaming NDJSON; `options.num_ctx`, `num_predict`, `temperature`, `seed`; `keep_alive`; optional `think`; `format` (JSON schema) for structured output (implemented in the provider, not used by any Phase 1 feature); `truncate: false` and `shift: false` (see below) |
| embeddings | `POST /api/embed` | batched `input` list, sent with `truncate: false`; a passage refused as too long is sent again alone with `truncate: true` |

Things to know (statements about Ollama's own behaviour come from its documentation, or
where marked "observed" from the run described above; check them against the version
you install):

* **A prompt that does not fit is refused, not shortened.** Left to itself the server
  shortens a prompt that is larger than the context window - dropping earlier messages
  or cutting the middle out of one - and its answer looks like any other (observed).
  The workbench therefore sends `truncate: false` and `shift: false` with every chat
  request; the server then answers with an error and the run fails with an explanation
  (observed). These two settings are not in the published parameter list of `/api/chat`.
  A server that does not know them will shorten silently; the "oversized prompt" line of
  the smoke script tells you which kind you have.
* **A model's own context length is a ceiling.** Asking for more than the model was
  built with does not give more (observed: 8 192 requested, 2 048 loaded). The workbench
  uses the smaller figure when the server reports it and says so on the run.
* **Context window.** Ollama's default context is small on GPUs with less than 24 GiB of
  memory. The workbench therefore sends `num_ctx` with every request (Settings → Context
  window, default 8192). A larger window needs more memory; if the model no longer fits
  on the GPU it runs partly on CPU and becomes much slower. Find the setting that fits
  your GPU with `ollama ps` (look at the CPU/GPU split) and the smoke script.
* **Embedding input.** Passages are at most 1 200 characters and are sent with
  `truncate: false`. One that the embedding model refuses as too long (observed: HTTP 400,
  "the input length exceeds the context length") is sent again alone with shortening
  allowed, and recorded: it is represented in semantic search by its beginning only, and
  the indexing job, the index status and every semantic search statement say how many
  such passages there are. An embedding model with a short input limit (256 or 512
  tokens) will shorten many passages; prefer one with a longer limit. A passage refused
  for another reason is skipped and counted; it is then not covered by semantic search.
  If the model refuses eight passages in a row, the job fails with the model's error
  instead: that is taken to mean the endpoint or the model is not working.
* **Do not expose Ollama.** Leave `OLLAMA_HOST` unset so it binds to loopback. The
  workbench never needs `OLLAMA_ORIGINS`.
* **Disable cloud features**: `OLLAMA_NO_CLOUD=1` (listed by `ollama serve --help` in
  0.40.25; the test server was run with it), or `"disable_ollama_cloud": true` in
  `~/.ollama/server.json` (from the documentation, not tried).
* **Model identity.** The digest reported by `/api/tags` is recorded with every AI run and
  every embedding index. If a model tag is updated, its digest changes; embeddings made
  with the old digest are kept but no longer used, and indexing must be run again.
* **Control tokens.** The server tokenises a whole prompt at once, so a chat template's
  control tokens are honoured wherever they stand, also inside a record (observed: a
  record containing them replaced the model's answer). The workbench breaks every such
  sequence in record-derived text before it is sent. No server setting was found that
  does this; it does not depend on one.
* **Choosing models.** Where the server says what a model can do, the workbench refuses
  a chat model that cannot chat, an embedding model that cannot embed, and "thinking" for
  a model without it (observed: the server answers such requests with HTTP 400 or 501).
* Cancelling in the UI closes the HTTP stream to the endpoint. With the toy model a
  follow-up request was answered immediately afterwards, which is consistent with
  generation having stopped; with a large model on a GPU this has not been observed. The
  smoke script measures it by timing a follow-up request.

### OpenAI-compatible servers

A local server that speaks `/v1/models`, `/v1/chat/completions` (SSE) and
`/v1/embeddings` can be selected by choosing provider "OpenAI-compatible". The address may be given with
or without a trailing `/v1`. This provider has been run against the scripted fake server
and against the `/v1` routes of one Ollama server (0.40.25, toy models); no other server
product has been tried and none is claimed to work.
These routes do not report model digests, so runs record the model name only, and the
context window is whatever the server was started with (the context-window setting is
not sent). They also offer no way to make the server refuse input that does not fit:
Ollama's `/v1/chat/completions` was observed to shorten an oversized prompt silently, and
embeddings made this way cannot be checked for shortened passages. Every answer produced
through such an endpoint carries a warning to that effect. Prefer the Ollama provider
when the server is Ollama. The same address policy and the same refusal of remote models apply; this
option does not make cloud APIs usable.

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
Several examiners sharing one *case* is the arrangement of the next section.

## Use by several examiners over a local network

Off unless configured. What it is: **one** workbench server, on the machine that holds
the data directory, and several examiners who open it in a browser from their own
machines and sign in. It is not several workbenches sharing a folder: two servers on one
data directory are refused, and a data directory on a network share is not supported.

```
examiner A's browser ─┐
examiner B's browser ─┼─ HTTPS ──▶ ForAI backend (one process) ──▶ Ollama
browser on the server ┘                 │
                                        └── data_dir
```

**What has been tried:** the automated tests (two and more signed-in browsers against
one application; a real server process with HTTPS and a certificate made for the tests;
that process asked through this one Linux machine's own network address), and one pass with a real browser on the same Linux machine, over HTTP and over HTTPS.
**What has not:** a second machine, a real network, IPv6, a browser on Windows, a certificate from a real
certificate authority, more than a handful of sessions. Treat this section as how it is
built, to be confirmed on the isolated network before casework.

### Setting it up

1. Decide the name or address the examiners will type (for example `forai.lab.example`
   or `192.168.10.20`) and have your organisation issue a certificate for it, with its
   private key, as PEM files. The workbench does not make certificates. A self-signed
   one works, but every browser will warn until the certificate is trusted on each
   workstation; do not teach examiners to click through that warning.
2. In `forai.toml`:

   ```toml
   host = "192.168.10.20"            # the server's address on the forensic LAN, or "0.0.0.0"
   allowed_hosts = ["127.0.0.1", "localhost", "[::1]", "forai.lab.example", "192.168.10.20"]
   accounts = true
   tls_certificate = "E:/ForAI/tls/forai.pem"
   tls_key = "E:/ForAI/tls/forai.key"
   ```

   The start is refused, with one sentence saying why, when `host` is not this machine
   itself and `accounts` or the certificate is missing, and when the certificate and key
   cannot be used together (a key protected by a password cannot). Keep the key file
   readable only by the Windows account that runs the workbench; nothing checks that.
3. Make the **first account**, on the server machine itself. It is an administrator.
   There are two ways, and both work only while no account exists; there is no default
   account and no default password.
   * **By command**, with any configuration, whether the workbench runs or not:

     ```
     scripts\start-forai.bat --first-account SIGN-IN-NAME
     ```

     It asks for the examiner's name, identifier and organisation and twice for the
     password. (`scripts/start-forai.sh` on Linux; `scripts\start-forai.ps1
     -FirstAccount SIGN-IN-NAME` in PowerShell.) With `host` set to one network address,
     as in the example above, **this is the only way**: nothing listens on `127.0.0.1` then.
   * **In a browser on the server machine**, where the workbench listens on this
     machine's own address as well: with `host = "0.0.0.0"` open
     `https://127.0.0.1:8765/`, with `host = "::"` open `https://[::1]:8765/` (the
     certificate is for another name, so this one browser warns; it is the machine
     itself). From anywhere else, and through the network address also on the server
     machine, the page says that it cannot be done there. `host = "::"` was not tried: the
     machines this was built and tested on have no IPv6.
4. Start the workbench. Signed in as that administrator, make the examiners' accounts under **Settings →
   Accounts**. Give each password to its owner in person: it has to be replaced at the
   first sign-in, so that nobody else knows the password an examiner acts under.
5. Allow the port through the server's firewall for the workstations' addresses only.
   The inference server stays reachable from the workbench server alone; examiners'
   browsers never talk to it.

`accounts = true` with `host = "127.0.0.1"` is also allowed (several people who take
turns at one workstation, each under their own name); no certificate is needed then.

### What an account is

* A sign-in name, the examiner's name and identifier as they are written into every
  audit entry, an organisation, a role, and a password of at least 12 characters (stored
  as an scrypt hash with its own salt; never logged, never shown). A password is
  brought into one form first (Unicode NFKC), so that it is the same however a keyboard
  writes its characters. Characters that cannot be seen are not kept in a name or an
  identifier; a space stands in their place.
* The sign-in name and the examiner identifier never change, and an account is never
  deleted, only disabled: old audit entries keep naming a person who existed.
* Two roles. An **administrator** makes and changes accounts, sets the model settings,
  deletes cases and reads the workbench's own log. An **examiner** does everything else.
  **Every account can open every case**: there are no permissions per case.
* A session ends when the examiner signs out or signs in again in the same browser,
  after `session_idle_minutes` without use, after `session_hours` in any case, when the
  password is changed, when the account is disabled, and when the server is restarted.
  What was typed and not saved is lost then.
* What an open page asks by itself is not use: its status line, the progress of a job,
  the lists it loads again because the job went on. The page marks such requests. A
  request that somebody did ask for is use from its beginning to its end: a long upload
  or an answer being written does not let the session idle out.
* Six wrong passwords for one sign-in name, or from one address, within a quarter of an
  hour close that name and that address for 30 seconds, then twice as long each time, up
  to a quarter of an hour. Attempts that arrive together count as if they had come one
  after another. When nothing failed for a quarter of an hour after the closure ended,
  the next one is 30 seconds again. Sessions that exist go on.
* The browser keeps which case was open and which records were pinned for the account that
  chose them. Another account signing in there gets none of it.

### What is recorded

* Every action in a case, under the examiner of the account that was signed in - as
  before, except that the name is no longer self-declared. Stopping a job or an answer
  that somebody else started is one of them.
* The first time in a session that an examiner opens a case, as `case.accessed` in that
  case's log, with the address the connection came from. Nothing of the case is given in
  that session before the entry is stored. This holds for an archived case, too.
* The export of a case's audit log, in that log, with the head that was exported.
* In the workbench's own log (Settings → Accounts, administrators): sign-ins, sign-outs,
  failed sign-ins (the name only when it is an account's: people type passwords into the
  wrong field), wrong current passwords when somebody changes their own, every change to
  an account, and every file fetched from the exports folder (who, which file, its size;
  logged when it is given, not when it has arrived). That page also compares the accounts
  as stored with what the log says was done to them and says when they differ.
* A report lists who the entries of the case's log name (`USER_GUIDE.md` §17).

### A lost password

An administrator sets a new one under Settings → Accounts; its owner replaces it at the
next sign-in. If no administrator can sign in: stop the server and run, on the server
machine,

```
scripts\start-forai.bat --reset-password SIGN-IN-NAME
```

(`scripts/start-forai.sh --reset-password …` on Linux; `scripts\start-forai.ps1
-ResetPassword …` in PowerShell.) It asks for the new password twice, refuses while the
server runs, and the workbench's log then says that the password was set by a command on
the server machine. Whoever can run this can already read the data directory. The plain
line `python.exe -m forai …` does not work in an installed bundle: the script sets where
the program is.

Both commands read their answers as lines from standard input when that is not a console,
so that a script can give them; they end with 0 when it was done and with another number
and one sentence when it was not. Neither has been run on a Windows workstation; the
Windows check that runs on every push starts both through `start-forai.bat`.

## Running as a service

Not provided. Run it in the examiner's session with the launch script; stop it by closing
the console window. Jobs that were running are marked interrupted at the next start and
can be resumed by the examiner; they go on where they stopped. An answer that was being
generated when the application stopped may have no run record; its `ai.run.started`
audit entry remains.
