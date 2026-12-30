# Deployment and configuration

## Supported arrangements

Two: one examiner on one workstation (the default, described first), and several
examiners who use one running workbench from their own machines over a local network
(switched on in the configuration file, see "Use by several examiners over a local
network" below).

Versions 0.2.0 to 0.3.0 are made for the first of these: one Windows workstation that stands alone,
with the model server on the same machine, which the workbench can start itself since
0.3.0. The second, and a model server on another machine, are in the program and switched
off, and their sections say how far each was run. Suiting the workbench to use over a local
network has begun with 0.3.0 (what a job and a page do when the model server is away) and
is not finished: nothing of it was run across two machines.

The workbench comes to a Windows workstation in one of two forms, and this guide holds
for both: the offline bundle, installed into a Python that is on the machine
(`OFFLINE_INSTALL.md`), or a folder with `ForAI.exe` that holds its own Python and is
only unpacked (`WINDOWS_EXE.md`, which says how the two differ). Where this guide says
`scripts\start-forai.bat`, the folder has `ForAI.exe` with the same options, and its
`forai.toml` lies beside the program.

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
data and a scripted fake inference server. A real Ollama server was run on Linux (one
version, CPU, toy models and small real models) and, by a program in two runs, on that
hosted Windows machine, started by the workbench itself with one small model (see
`docs/KNOWN_LIMITATIONS.md`). It has **not** been run on a Windows 10/11 workstation,
with Ollama as its installer sets it up there, or with any other real inference server.
Treat what the sections below say about Ollama on Windows as written from documentation,
to be confirmed on the target workstation.

After an installation, an update, or a change of Python, `scripts\validate-forai.bat` compares
what the installation gives for files with known contents with the right answers and writes a
record to sign. It starts a server of its own with a new data directory and default settings; it
does not read `forai.toml` or `data_dir`. See `docs/VALIDATION.md`.

## Configuration file

`forai.toml` (see `forai.example.toml`) is read at start-up from the path given with
`--config`, else from `FORAI_CONFIG`, else from the working directory. The start scripts give
a `forai.toml` that lies beside the `scripts` folder as `--config`, so with them that file
comes before `FORAI_CONFIG`. A relative path in it is meant from the folder the program was
started in; the start scripts start it in the program's folder.

Each key can also
be set as an environment variable `FORAI_<KEY>` (lists separated by `;` on Windows, `:`
elsewhere). In `FORAI_ALLOWED_HOSTS` a `;` separates on every system, and a `:` inside the
brackets of an IPv6 address never does: `127.0.0.1;[::1];forai.lab.example`. Environment beats
file.

**What is written wrongly stops the start**, with one sentence that names it: a file that is not
valid TOML, a key that does not exist (with the key that was probably meant), a word where a
number belongs, a number outside the limits given below, something other than true or false for
a switch, an importer module that cannot be loaded, a number or a list where a text between
quotation marks belongs, a path that this machine cannot use or that holds a control
character, a folder for `frontend_dist` that does not exist, a name in `allowed_hosts`
that no browser sends (one with a port, a path, `*`, or letters other than a to z - an
international name is written in its `xn--` form), a list of `allowed_hosts` that names nobody.
Nothing is changed to the nearest permitted value. The exit code is 4 for all of these and for
a data directory that cannot be made or written to (a drive that is not there, a file where the
folder should be) or whose registry this version cannot use (written by a newer version, or
damaged: go back to the version that wrote it or to a copy; nothing in it is changed), 5 for a port that another program uses, 3 for a second copy on the same data
directory. A byte order mark at the beginning of the file, which Notepad ("UTF-8 with BOM") and
Windows PowerShell write, says nothing and is passed over; a file saved as UTF-16 ("Unicode" in
Notepad) is refused with that sentence. **One thing cannot be noticed**: an environment variable `FORAI_...` that no key belongs
to, such as a misspelled one, because scripts have variables of their own that begin so. Compare
*Settings → Workstation policy* with what you set; it shows the listen address, accounts, the
two inference switches, whether the workbench starts Ollama and what came of it, the import
folders and the data directory.

| Key | Default | Meaning |
| --- | --- | --- |
| `data_dir` | `forai-data` | registry, case folders, exports, temporary uploads |
| `host` | `127.0.0.1` | listen address. Any other than this machine itself is refused at the start unless `accounts` is on and a certificate and key are set |
| `port` | `8765` | listen port (1 to 65535) |
| `allowed_hosts` | `127.0.0.1`, `localhost`, `[::1]` | accepted `Host` header names, as a browser sends them and without a port: letters a to z, digits, `-`, `_` and `.`, or an IP address; an IPv6 address in brackets (they are added where they are missing). With `--open-browser` the browser is opened only if the address it would open is among them; otherwise the start says so and goes on |
| `accounts` | `false` | examiners sign in, and each acts under the examiner of their account ("Use by several examiners over a local network" below) |
| `tls_certificate`, `tls_key` | *(none)* | certificate and private key for HTTPS (PEM files, the key without a password); both or neither. They are loaded before the start, which is refused when they cannot be used |
| `session_idle_minutes` | `30` | with accounts: a session not used for this long ends (1 to 1440) |
| `session_hours` | `12` | with accounts: any session ends after this long (1 to 168) |
| `allow_lan_inference` | `false` | permit an inference endpoint on a private network address |
| `allow_public_inference` | `false` | permit an endpoint on a public address. Leave off |
| `inference_ca_file` | *(none)* | for an inference endpoint at an `https://` address: a PEM file with the certificate of the laboratory's certificate authority, or the server's own. With it the server's certificate is checked against this file alone; without it against the public authorities that came with the workbench. Read once, before the start, which is refused when the file gives no certificate, holds a damaged one or holds a private key (at most 1024 KiB) |
| `start_ollama` | `false` | the workbench starts the Ollama server on this machine itself where the endpoint in Settings is Ollama's at an address of this machine and nothing answers there, and ends it when it ends ("The workbench starts Ollama itself" below) |
| `ollama_program`, `ollama_models` | *(none)* | with `start_ollama`: the program to start, where it is not found as `ollama` in a folder of `PATH`; the folder of models the started server uses, where it is not Ollama's usual one. A program or a folder that does not exist stops the start, and so does either of them while `start_ollama` is off |
| `import_roots` | *(empty)* | folders from which large files may be imported by path |
| `max_concurrent_jobs` | `2` | background jobs that run at the same time, of all cases and examiners together: imports, embeddings, and every task on the other pages that is shown with a progress bar or as a job. At least 1; further ones wait |
| `import_cache_mb` | `256` | memory, in MiB (0 to 65536), that an import, and each of the two jobs that look for identifiers and build conversations, may use to keep pages of the case database at hand. Used as needed, not reserved. `0` leaves SQLite's own default of about 2 MB. `scripts/measure_import.py --compare-cache` shows what it changes on a given machine; on the machines it was tried on (Linux, and a hosted Windows Server at 120,000 records) it changed nothing measurable |
| `import_wal_mb` | `256` | how large the write-ahead log of a case database may grow during an import, and during the two jobs that look for identifiers and build conversations, before it is moved into the database, in MiB (0 to 65536) of disk space beside the case. `0` leaves SQLite's own default of about 4 MB, with which every batch of an import also flushed the database to the disk: on the Windows machine measured that was nine tenths of an import's time (120,000 records: 180 s with `0`, 43 s with `256`). The log is moved when the import or the job ends. `scripts/measure_import.py --compare-wal` shows what it changes for an import on a given machine, `scripts/measure_case.py --where --wal-mb N` for the jobs as well |
| `max_upload_bytes` | 64 GiB | largest browser upload (source file or case archive) |
| `frontend_dist` | `frontend/dist` beside `backend/` | folder holding the built user interface; without it the API runs alone |
| `extra_importer_modules` | *(empty)* | additional importer modules to load; one that cannot be loaded stops the start |

`import_roots` empty means import by path is disabled. A path is checked against the
roots when a file is registered and again every time it is read; network (UNC) and device
paths are refused.

These are deliberately **not** editable from the UI: a change to where data may be sent
or read from should require access to the machine's configuration, not a click.

Settings that *are* in the UI are stored in `registry.db`, and every change is an entry of the
workbench's own log: the examiner's name, identifier and organisation, and everything about
the model server - provider type, endpoint address (checked against the policy above), API
key, the chat, embedding and picture model, lengths, sampling, timeouts, embedding and
retrieval, and how many answers are generated at the same time. `USER_GUIDE.md` §2, "Every
setting", has each with its default and its limits. (The colours are kept by the browser.)

When inference settings are saved, the endpoint address is checked against the policy
and, if the endpoint answers, the chosen models are looked up: a model the endpoint does
not offer, or one it serves from a remote host, is refused. If the endpoint cannot be
reached the choice is saved and checked before each use. A model for pictures is refused
unless the endpoint is Ollama's and reports that the model takes pictures. A stored API key is
kept only while provider type and endpoint address are unchanged. It stands in `registry.db`
as it was entered, not encrypted; the page and the log do not show it.

Nothing about the model, the server address or the hardware is compiled in.

## Data directory layout

```
data_dir/
  registry.db                 list of cases, settings, workbench-level audit log
  forai.lock                  locked while the application runs (see below)
  cases/<case-uuid>/
    case.db                   everything about one case (SQLite, WAL: while the case is in
                              use, case.db-wal and case.db-shm lie beside it)
    sources/<sha256>/<name>   staged copies of source files, marked read-only
    vectors/index_<id>.f32    embedding matrices
  exports/                    what was written for use outside the workbench: case archives
                              (.forai-case.zip), side-by-side translation files
                              (.translation.html), files of reports (.report.html, .docx,
                              .csv, .json), each named <case number>_<12 hex digits of the
                              case's identifier>_<UTC time>_<6 hex digits>
  tmp/                        case archives while they are received, checked or written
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
* What lies in `exports/` is not removed when a case is deleted. The page then says how many
  files of that case are still there; remove them by hand if they must go. They hold text
  from the evidence.
* A case database written by an older version is brought up to date when it is opened.
  One written by a newer version is refused.
* Put `data_dir` on local NVMe storage. Do not put it on a network share: SQLite's
  locking is not reliable there. The volume decides how fast a case is written: on one
  hosted Windows machine a case of a million records was imported in under 6 minutes on one of
  its volumes and in 15 to 22 on the other, with the same code
  (`KNOWN_LIMITATIONS.md`, "The same on Windows").
  `.venv\Scripts\python scripts\measure_case.py --where --data-dir FOLDER --records N`
  says what a volume does before cases are put on it.
* Exclude `data_dir` from cloud-sync and from any backup product that uploads off-site,
  and from real-time antivirus scanning if your policy allows (it slows ingestion).
* Back up by exporting cases, or by copying the folder **while the workbench is stopped**.

## Inference endpoint policy

| Endpoint address | Default | To allow |
| --- | --- | --- |
| loopback (`127.0.0.1`, `[::1]`, `localhost`) | allowed | — |
| private network (10/8, 172.16/12, 192.168/16, fc00::/7, link-local, and the other ranges that are not routed on the Internet) | refused | `allow_lan_inference = true` |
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
| chat | `POST /api/chat` | `options.num_ctx`, `num_predict`, `temperature`, `seed`; `keep_alive`; optional `think`; `truncate: false` and `shift: false` (see below). Questions on AI Analysis are streamed (NDJSON). Every task with a fixed reply structure (names, summaries, lists of contradictions, ratings, translations) is sent without streaming and with `format` (a JSON schema). A picture is sent as `images` with one message, to a model that reports `vision` only |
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
* **Do not expose Ollama.** Leave `OLLAMA_HOST` unset so it binds to loopback, unless it
  is to serve workstations of an isolated network ("The model server on another machine",
  below). The workbench never needs `OLLAMA_ORIGINS`.
* **Disable cloud features**: `OLLAMA_NO_CLOUD=1` (listed by `ollama serve --help` in
  0.40.25; the test server was run with it), or `"disable_ollama_cloud": true` in
  `~/.ollama/server.json` (from the documentation, not tried).
* **Model identity.** The digest reported by `/api/tags` is recorded with every AI run and
  every embedding index. If a model tag is updated, its digest changes; embeddings made
  with the old digest are kept but no longer used, and indexing must be run again.
* **Control tokens.** The server tokenises a whole prompt at once, so a chat template's
  control tokens are honoured wherever they stand, also inside a record (observed: a
  record containing them replaced the model's answer). The workbench breaks the sequences
  that are shaped like the control tokens it knows of in record-derived text before it is
  sent. The list is of shapes and not complete: a template that marks turns with plain words
  is not covered (`THREAT_MODEL.md`, T1). No server setting was found that does this.
* **Choosing models.** Where the server says what a model can do, the workbench refuses
  a chat model that cannot chat, an embedding model that cannot embed, and "thinking" for
  a model without it (observed: the server answers such requests with HTTP 400 or 501).
  What each kind of work asks of a model, and the models that were looked at, are in
  `MODELS.md`.
* Stopping an answer on AI Analysis closes the HTTP stream to the endpoint. A request of a
  batch task (names, ratings, translations, summaries, pictures) is not broken off: the job
  ends after it, and its reply is recorded. With the toy model a
  follow-up request was answered immediately afterwards, which is consistent with
  generation having stopped; with a large model on a GPU this has not been observed. The
  smoke script measures it by timing a follow-up request.

### The workbench starts Ollama itself

Off unless configured: `start_ollama = true` in the configuration file. Without it the
workbench starts no program, and Ollama is started as before - by its own application, as
a service, or by hand - before the workbench is.

With it, the workbench looks, when it starts and whenever the inference settings are
saved, at the endpoint in **Settings → Inference server**:

* Where the type is Ollama and the address is one of **this machine** (`127.0.0.1`,
  `localhost`, `[::1]`; `http://127.0.0.1:11434` unless it was changed) and **nothing
  answers there**, it starts `ollama serve` and waits, for at most 60 seconds, until the
  server answers. The page can be used meanwhile; the dashboard and **Settings →
  Workstation policy** say what is happening.
* Where **something answers already** - Ollama's own application, a service, a server
  another program started - that server is used as it is. The workbench did not start it,
  does not end it, and changed nothing about how it runs: what is said below about what
  the started server is told does not hold for it.
* For **any other endpoint** - another machine, an encrypted address, a server of the
  OpenAI-compatible type - nothing is started, and the page says why.

**What the started server is told**, whatever the environment of the machine says:

| | |
| --- | --- |
| `OLLAMA_HOST` | the address of the endpoint, on this machine: the server the workbench starts is never reachable from another machine, also where the machine's environment says `0.0.0.0` |
| `OLLAMA_NO_CLOUD=1` | no cloud models and no web search |
| `OLLAMA_MODELS` | only where `ollama_models` names a folder; otherwise Ollama's usual one, or what the machine's environment says |

Everything else in the environment (`OLLAMA_KEEP_ALIVE`, `OLLAMA_NUM_PARALLEL`, the
settings of a graphics card) is passed on as it is.

**Which program.** `ollama_program` where it is set. Otherwise a program named `ollama`
(`ollama.exe` on Windows) in a folder of `PATH`, where only whole paths count - never the
current folder or a relative entry - and on Windows then the folder Ollama's installer
uses (`%LOCALAPPDATA%\Programs\Ollama`). The workbench brings no Ollama and no model:
both are installed as before ("Models" in `OFFLINE_INSTALL.md`). Where no program is
found, the page says so and names the key.

**What ends when.** The server the workbench started ends when the workbench ends, and
when the settings are saved for another endpoint. On Windows that also holds when the
workbench is ended from outside - its window closed, its process ended in the Task
Manager - and for every process the server started for a model: Windows ends them
together with the workbench. On Linux and macOS it holds where the workbench ends in
order (Ctrl+C, a stop signal); a workbench that is killed there leaves the server running,
and the next start finds and uses it. A started server that ends by itself is not started
again by itself: the page says that it ended, with its exit code and the file that holds
what it wrote, and **Save inference settings** starts it again.

**What is recorded.** Each start is an entry of the workbench's log
(`inference.server_started`): the program with its SHA-256, the address, the version the
server gave and the folder of models where one was named. What the server writes goes to
`ollama-server.log` in the data directory; the file of the start before is kept as
`ollama-server.previous.log`. The file is not cut while the server runs.

**Beside another program that brings its own Ollama.** A program that starts an Ollama
server of its own at another port, with its own folder of models, has to be running
before the workbench is pointed at that port, or the workbench would start a server there
with *its* folder of models, which the other program then finds and uses. Either leave
`start_ollama` off on a machine where the endpoint is another program's server, or keep
the workbench's endpoint at an address of its own.

> **What was run.** On Linux, a real Ollama server (0.40.25) was started and ended by the
> workbench this way, at the usual address and at another one, in an environment that said
> `OLLAMA_HOST=0.0.0.0`: it listened on `127.0.0.1` alone, its own log said that the cloud
> was off, and with a small chat model loaded nothing of it was left after the workbench
> had ended. On a hosted Windows machine a program did the same with Ollama 0.40.25 from
> its archive without an installer, and ended the workbench from outside with a model
> loaded: nothing of the server was left (`KNOWN_LIMITATIONS.md`, "A model server that the
> workbench starts"). No person has tried it on a workstation.

### OpenAI-compatible servers

A local server that speaks `/v1/models`, `/v1/chat/completions` (SSE) and `/v1/embeddings`
can be selected by choosing provider "OpenAI-compatible". The address may be given with or
without a trailing `/v1`. This provider has been run against the scripted fake server and
against the `/v1` routes of one Ollama server (0.40.25, toy models); no other server product
has been tried and none is claimed to work. These routes do not report model digests, so
runs record the model name only, and the context window is whatever the server was started
with (the settings for the context window, thinking and keeping the model loaded are not
sent; the first is used to decide how much to give). Pictures are not given to a model
through these routes. They also offer no way to make the server refuse input that does not
fit: Ollama's `/v1/chat/completions` was observed to shorten an oversized prompt silently,
and embeddings made this way cannot be checked for shortened passages. Every answer produced
through such an endpoint carries a warning to that effect. Prefer the Ollama provider when
the server is Ollama. The same address policy and the same refusal of remote models apply;
this option does not make cloud APIs usable.

## The model server on another machine of an isolated forensic LAN

The workbench stays where it is - on the workstation, with the cases - and asks a model
server on another machine of the same isolated network: a machine with more memory for
models than a workstation's graphics card has, an Apple Silicon machine for example. That
is a matter of two settings, and of what is said below about the network.

> **What was run, and what was not.** On 26 December 2026 a real Ollama server (0.40.25,
> Linux) was bound to a network address of the development machine and to nothing else, and
> the workbench on the same machine was pointed at that address: refused without
> `allow_lan_inference`, and with it the smoke test passed and the application listed the
> server's models, built embeddings, searched by meaning and answered a question, each run
> recorded with the model's digest. The encrypted arrangement of step 4 was run the same
> day and the same way: Ollama on loopback, nginx 1.24 in front of it at the network
> address with a certificate of a made-up authority, the workbench with `inference_ca_file`.
> Without the file, and with another authority's, the connection was refused with the
> reason; with it the smoke test passed (pictures included), and the application listed the
> models, built embeddings, searched and answered a question. **Never run:** a second
> machine, a real network between the two, macOS, Apple Silicon, a proxy other than nginx
> on Linux, a model of the size such a machine is bought for, and more than one workstation
> asking at once. What is said of a Mac in step 1 is taken from Ollama's own documentation
> and was not tried on one.

1. **On the model server**, let Ollama listen on its network address: it listens on
   `127.0.0.1` only unless `OLLAMA_HOST` says otherwise. Where Ollama runs as the macOS
   application, its documentation gives `launchctl setenv OLLAMA_HOST "0.0.0.0:11434"` and
   a restart of the application; set `OLLAMA_NO_CLOUD=1` the same way. Ollama has no
   authentication of its own: restrict the port with that machine's firewall to the
   addresses of the workstations, and give the machine a fixed address.
2. **On each workstation**, set `allow_lan_inference = true` in the configuration file and
   start the workbench again; then enter the server's address in **Settings → Inference
   server** as an IP address (`http://192.168.10.5:11434`). A name is refused (see the
   endpoint policy above), and so is the address until the switch is set. Nothing is
   encrypted this way: step 4 is the arrangement that encrypts.
3. **Check it** from the workstation: `scripts/smoke_ollama.py --base-url
   http://192.168.10.5:11434 --allow-lan --chat-model … --embedding-model …`, then **Test
   connection** in Settings. The table under **Which model for which work** then shows what
   that server reports about its models.

4. **To encrypt the way.** Ollama speaks plain HTTP and has no certificate of its own, so
   something in front of it does the encrypting. Of step 1, the firewall rule, the fixed
   address and `OLLAMA_NO_CLOUD=1` stay as they are; `OLLAMA_HOST` is not set:
   * **On the model server**, leave Ollama on `127.0.0.1` (no `OLLAMA_HOST`, or take it back)
     and run a reverse proxy that listens on the network address over HTTPS and passes every
     request on to `http://127.0.0.1:11434`. Which proxy is the laboratory's choice; what it
     has to do is under the configuration below. Then only the encrypted port is open to the
     network.
   * **Its certificate** is issued by the laboratory's certificate authority *for the
     server's IP address* (a subject alternative name of the kind "IP address"): the
     workbench takes an address and no name, and a certificate made out for a name alone is
     refused as not naming the address. A laboratory without an authority can make a
     certificate that the server signs itself and give that one to the workstations. Where
     the authority issues through another one in between, the proxy sends that
     certificate along with its own, or the file holds it too.
   * **On each workstation**, copy the authority's certificate - the certificate, never its
     key - to a folder that examiners cannot write to, and name it in the configuration
     file: `inference_ca_file = "E:/ForAI/tls/laboratory-authority.pem"`, beside
     `allow_lan_inference = true`. Start the workbench again and enter the address as
     `https://192.168.10.5:11443`.
   * **Check it**: `scripts/smoke_ollama.py --base-url https://192.168.10.5:11443
     --allow-lan --ca-file E:\ForAI\tls\laboratory-authority.pem --chat-model …
     --embedding-model …`. **Settings → Workstation policy** then shows the file with the
     SHA-256 of what was read from it, and whether the way to the model server is encrypted.

   What was run as the proxy, for nginx (the addresses and files are examples):

   ```
   server {
     listen 192.168.10.5:11443 ssl;
     ssl_certificate     /etc/forai/model-server.pem;
     ssl_certificate_key /etc/forai/model-server.key;
     ssl_protocols TLSv1.2 TLSv1.3;
     client_max_body_size 64m;        # a picture or a batch of passages is larger than 1 MB
     location / {
       proxy_pass http://127.0.0.1:11434;
       proxy_http_version 1.1;
       proxy_buffering off;           # an answer is passed on as it is written
       proxy_request_buffering off;
       proxy_read_timeout 3600s;      # longer than the workbench's request timeout
       proxy_send_timeout 3600s;
     }
   }
   ```

   Whatever the proxy is, it has to do these three things, and each was seen to matter:
   * **take large requests.** With nginx's own limit a request of 2 MB was answered `413` by
     the proxy and never reached the model server; a picture given to a model and a batch of
     passages to embed are of that size.
   * **pass the model server's answers on unchanged, errors too.** The workbench tells a
     prompt that does not fit from other failures by what Ollama answers. Through a proxy
     that could not store a large request, the smoke test's two checks of that came back as
     the proxy's own `500` and were marked, and passed once the proxy passed requests
     through.
   * **wait as long as the workbench does** for an answer (its request timeout, 600 seconds
     unless changed in Settings), and hand an answer on while it is being written.

   What the setting does, and what it does not:
   * With a file named, **nothing else is trusted**: not the public authorities, not the
     machine's own store, and no certificate file named in the environment.
   * A certificate is refused with one of three reasons: the authority does not vouch for
     it (another authority, a certificate in between that the server did not
     send, a certificate not made for a server), it does not name the address, or it - or
     the authority's - is not valid at this machine's date. The last is as often the clock
     of a machine that has no network as the certificate. An `https://` address at which
     nothing answers encrypted - Ollama's own port, where the proxy's was meant - is said
     to be that.
   * The file holds certificates and nothing else. One with a private key in it is refused
     (the authority's key belongs on no workstation), and so are a file saved as UTF-16, as
     Windows PowerShell writes one with `>`, and a file in which one certificate is damaged,
     each with its reason. Notes beside the certificates are read past.
   * The file is **read once**, when the workbench starts. A file replaced later counts from
     the next start, and the hash on the Settings page is of what was read.
   * There is **no way to switch the check off**, and none is wanted.
   * It does not ask whether a certificate was withdrawn (no revocation list is read), and
     the workbench shows the server no certificate of its own: the server cannot tell one
     workstation from another by it, so the firewall rule of step 1 is still needed.

What changes when the model server is another machine:

* **Without step 4, text of the case crosses that network unencrypted**, and so does every
  picture given to a model. The Settings page says so in **Workstation policy**. Use the
  unencrypted arrangement only on a physically isolated network. With step 4 the way
  between the workstation and the proxy is encrypted; on the model server itself, between
  the proxy and Ollama, it is not.
* **It is the server's memory that counts** for which model fits and how fast it answers,
  not the workstation's (`MODELS.md` §3).
* **Several workstations share one queue.** Ollama's documentation: requests for a model are
  processed in parallel only as far as `OLLAMA_NUM_PARALLEL` and the memory allow, the rest
  wait, and beyond `OLLAMA_MAX_QUEUE` (512) the server answers that it is overloaded
  (observed with 0.40.25 and a queue of one: HTTP 503, "server busy, please try again",
  at once). A request that waits longer than the workbench's request timeout is a failed
  run, recorded as one. How the workbench behaves beside other workstations has not been
  tried.
* **A job waits for a server that is away.** A model server on another machine restarts,
  loses its network or is busy while a job of an hour runs on a workstation. Where the
  server cannot be asked - no connection, the answer of a full queue, or a proxy's answer
  that the server behind it is away (HTTP 502, 503, 504) - a job asks again, after 1, 2,
  4, 8 and then every 15 seconds, for as long as **Settings → Wait for the model server in
  a job** says (120 seconds unless changed; 0: not at all). Its line on the page says that
  it waits and for how long, it can be cancelled meanwhile, and the request that is then
  answered is recorded with how long was waited and how often it was tried. Nothing is
  sent twice: a request that was not answered was not recorded, and the model is looked up
  again before each try. When the time is over, the request has failed as before. A
  request that *did* arrive and was not answered in time (the request timeout) is not
  asked again: nobody knows what the server is still doing with it. And what a person
  waits for is never held: a question on AI Analysis and the start of a job fail at once,
  with the reason.
* **The pages do not wait for the model server.** Whether the server answers is asked in
  the background, at most every five seconds while a page asks, and the page gets what was
  last heard. Before, with a server machine switched off, every page that asked waited for
  the connect timeout (measured: 2 seconds each, eight pages at once 2 seconds each).
  "connected" on the dashboard can therefore be up to five seconds old, plus the time the
  asking takes.
* **A proxy's own answer is said to be the proxy's.** With the model server behind an
  encrypting proxy stopped, the proxy answers with a page of its own (observed: nginx,
  HTTP 502); the workbench says that what stands in front of the model server answered
  that it did not, and passes on none of that page.
* **A new connection for every request** is kept as it is. Measured with the encrypting
  arrangement of step 4 on one machine: a request over a new encrypted connection took 2
  to 4 milliseconds longer than one over a kept connection (the list of models 3.9 ms
  against 1.7 ms), which is nothing beside a request that a model answers; a real network
  adds its own round trips to that, which was not measured.
* **Keep the server machine awake.** A machine that sleeps takes no connection; a job then
  waits as said above and fails when the time is over. (From how such machines behave in
  general; not tried on one.)
* **The model's identity is still recorded** with every run: its name and the digest that
  server gave. A model replaced on the server shows as another digest.
* Nothing else moves: the cases, the index, the log and the browser stay on the workstation.

Several workstations sharing one model server is therefore a configuration matter.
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

**What has been tried:** the automated tests (two and more signed-in browsers against one
application; a real server process with HTTPS and a certificate made for the tests; that
process asked through this one Linux machine's own network address), and one pass with a
real browser on the same Linux machine, over HTTP and over HTTPS. **What has not:** a second
machine, a real network, IPv6, a browser on Windows, a certificate from a real certificate
authority, more than a handful of sessions. Treat this section as how it is built, to be
confirmed on the isolated network before casework.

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
4. Start the workbench. Signed in as that administrator, make the examiners' accounts under
   **Settings → Accounts**. Give each password to its owner in person: it has to be replaced
   at the first sign-in, so that nobody else knows the password an examiner acts under.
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
* The page **Settings → Accounts** makes accounts, changes a name or an organisation, gives a
  role, disables and enables, and sets a password. Every change is an entry of the workbench's
  log with the value before and after. Entries made under an earlier name keep it. The last administrator that is not disabled cannot be disabled or made an examiner.
* Two roles. An **administrator** makes and changes accounts, sets the model settings,
  deletes cases and reads the workbench's own log. An **examiner** does everything else.
  **Every account can open every case**: there are no permissions per case.
* A session ends when the examiner signs out or signs in again in the same browser,
  after `session_idle_minutes` without use, after `session_hours` in any case, when the
  password is set by an administrator or changed by the owner in another browser (the one in
  which it was changed goes on), when the account is disabled, when the same account signs in
  in an eleventh browser (the oldest session ends), and when the server is restarted.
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
  logged when it is given, not when it has arrived), settings of the model server, and cases
  made, archived, reopened, exported, imported and deleted. The page shows the newest 200
  entries; the log is in `registry.db`. It also compares the accounts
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

## Commands and scripts

Shown for Windows, run in the folder of the program. On Linux the scripts end in `.sh` and
Python is `.venv/bin/python`.

| Command | What it is for |
| --- | --- |
| `scripts\start-forai.bat` | starts the workbench and opens the browser. `--no-browser` leaves the browser closed; every other option is passed on (next table). `start-forai.ps1` takes `-Config FILE`, `-NoBrowser`, `-FirstAccount NAME` and `-ResetPassword NAME`. `start-forai.sh` opens a browser only with `--open-browser` |
| `scripts\check-bundle.bat`, `scripts\install-offline.bat`, `scripts\verify_bundle.py`, `scripts\installation_record.py` | checking the bundle, installing, checking the installed files, the record of the installation: `OFFLINE_INSTALL.md` |
| `scripts\validate-forai.bat` | the comparison with known answers: `VALIDATION.md` |
| `.venv\Scripts\python scripts\smoke_ollama.py` | checks a real model server and the models you will use: `OFFLINE_INSTALL.md`. `--help` lists the options |
| `.venv\Scripts\python scripts\measure_import.py --data-dir FOLDER` | how fast this machine imports, on the volume of that folder; removes what it wrote. `--rows N`; `--where` and `--profile` (where the time goes); `--compare-wal` and `--compare-cache` (what the two `import_` settings change); `--keep` |
| `.venv\Scripts\python scripts\measure_case.py --data-dir FOLDER --records N` | makes a case of about that size from generated records and times nearly every request of the pages. `--json FILE` writes the figures; `--embed N`, `--dimensions N` and `--repeats N` limit what is done; `--where` says of each job that writes how much of its time went into committing, which is the part that depends on the disk; `--wal-mb N` measures with that value of `import_wal_mb`; `--keep`; `--try-index SQL` is for whoever changes the program. A million records take a long time and several gigabytes (`KNOWN_LIMITATIONS.md`, "At the size of a case") |
| `.venv\Scripts\python scripts\demo.py` | the workbench with generated data and a scripted model, to look at the pages. `--port` (8765), `--fake-port`, `--data-dir` (a temporary folder), `--scale N` (more records), `--token-delay`. **Nothing it answers is analysis; never load real data there** |

The options of the program itself, which the start scripts pass on:

| Option | Meaning |
| --- | --- |
| `--config FILE` | the configuration file |
| `--open-browser` | open the address in the browser when the server is ready and it is this server that answers there |
| `--first-account SIGN-IN-NAME` | make the first account, then end ("Setting it up" above) |
| `--reset-password SIGN-IN-NAME` | set a new password, then end ("A lost password" above) |
| `--version` | print the version, then end |
| `--help` | print the options, then end |

A start that is refused says why in one sentence and ends with another number than 0:

| Number | Why |
| --- | --- |
| 3 | a workbench is running on the data directory already (also: the server ended while it was starting) |
| 4 | the configuration cannot be used: the file, a key, a value, the certificate, the listen address, an importer module; or the data directory cannot: it cannot be made or written to, or its registry is of a newer version or damaged |
| 5 | the port cannot be used, mostly because another program is using it. Close that program, or set another `port` |

The port is taken before anything in the data directory is touched, and with `--open-browser`
the address is asked first whether it is this server that answers there. If it is not - on
Windows another program can hold the same port for a part of the machine's addresses - the
browser stays closed and the window says so.

Windows PowerShell and the `.bat` files return that number. The `.bat` files wait for a key
before their window closes; set `FORAI_NO_PAUSE=1` to run them unattended.

What a browser shows as plain text instead of the page: `unexpected Host header` - the name or
address typed is not in `allowed_hosts`; `this workbench answers only on the machine it runs
on...` - another machine asked, and accounts or HTTPS are not on.

## Running as a service

Not provided. Run it in the examiner's session with the launch script; stop it by closing
the console window. Jobs that were running are marked interrupted, at the latest at the next
start, and can be resumed by the examiner (*Evidence → Jobs*); they go on where they
stopped. An answer that was being generated when the application stopped may have no run
record; its `ai.run.started` audit entry remains.
