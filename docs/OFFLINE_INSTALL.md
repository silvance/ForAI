# Offline installation

The workbench is meant to run on a workstation with no route to the internet. Everything
it needs is prepared on a connected machine, checked, and carried across.

> **Status – what has been tried.** On a hosted Windows Server 2025 machine (GitHub
> Actions, every push): building the Windows bundle into a folder with a space in its
> name, `install-offline.bat` through the Python launcher and with `-Python`, a second run
> of the installer over the existing environment, `start-forai.ps1` and
> `start-forai.bat`, the refusal of a second copy on the same data directory, and
> `scripts\demo.py` with the fake model to a case that passes verification
> (`.github/scripts/windows-install-check.ps1`). On Linux: building the bundle for
> Windows and for Linux, checking it with `verify_bundle.py`, and an offline installation
> from the Linux bundle followed by the demonstration.
>
> **What has not been tried.** Windows 10 or 11, and any workstation: the Windows
> machine was a hosted server image with a network connection (pip ran with the package
> index disabled, which is not the same as a machine with no network). No bundle was
> carried from one machine to another. Ollama was never run on Windows, and no GPU was
> available anywhere. Treat the first installation on the workstation as a test of these
> instructions, run the install check there (below), and report problems.

## What you need to stage

| Item | Where it comes from | Notes |
| --- | --- | --- |
| ForAI offline bundle | built with `scripts/build_offline_bundle.py` (below) | application source, built UI, Python wheels, scripts, docs, synthetic samples, the files with known answers for a validation run. The automated test suite is not included |
| Python 3.12 (64-bit) installer | python.org, "Windows installer (64-bit)" | the application needs Python 3.11 or newer; the bundle's wheels fit exactly one Python version, so build the bundle for the version you install (`--python-version`, default 3.12) |
| Ollama for Windows installer | ollama.com download page | verify the publisher signature before transfer |
| Model files | see "Models" below | several GB each |

Record the SHA-256 of each item on the connected side and check it again after transfer.

## 1. Build the bundle (connected machine)

Requirements: Git, Python 3.11+ **with pip**, Node.js 20+ with npm. The builder calls
`python -m pip download`, so run it with an ordinary Python installation or a `venv`
environment; an environment created by `uv` has no pip and the builder stops with a
message saying so.

```
git clone <repository> forai && cd forai
cd frontend && npm ci && npm run build && cd ..
python scripts/build_offline_bundle.py --target windows --python-version 3.12 --zip
```

* `npm ci` installs exactly the versions in `frontend/package-lock.json`. Node.js is
  needed only here; the offline machine never runs it.
* Python dependencies are downloaded as wheels for the *target* platform with
  `pip download --require-hashes`: a file whose SHA-256 is not in
  `backend/requirements.lock.txt` is rejected. Lock entries that apply only to another
  operating system or Python version are decided for the target machine, not for the
  machine running the builder, and the builder then checks that the downloaded wheels
  need nothing that is missing; if they do it fails rather than produce a bundle that
  would not install.
* The result is `offline-bundle/` (and `offline-bundle.zip`) with a `SHA256SUMS.txt`
  covering every file and a `BUNDLE_TARGET.txt` naming the platform and Python version.
  The script prints the hash of the zip; write it down.
* While the bundle is being built the folder contains `BUNDLE_INCOMPLETE.txt`. If that
  file is present, the build did not finish: do not transfer the folder.
* The built UI must exist (`frontend/dist`); the builder refuses to run without it unless
  `--allow-missing-ui` is given.

Other targets: `--target linux`, `--target linux-arm64`, `--target macos-arm64` (for a
future Apple Silicon machine). `--platform <pip tag>` (repeatable) overrides the preset.

## 2. Transfer

Use your laboratory's procedure for moving software onto the forensic network
(write-once media, scanned and logged). Check the zip against the recorded hash before
unpacking it.

## 3. Install on the offline workstation

1. Install Python with the staged installer. "Install for all users" and the `py`
   launcher are recommended; adding Python to PATH is not required.
2. Unpack the bundle to a folder of your choice, for example `C:\ForAI`. Avoid folders
   that are synchronised or backed up to cloud storage.
3. Run `scripts\install-offline.bat` (or `scripts\install-offline.ps1` from PowerShell).
   It:
   * checks that the 64-bit Python named in `BUNDLE_TARGET.txt` is installed (through the
     `py` launcher, or the interpreter given with `-Python <path to python.exe>`);
   * verifies every file against `SHA256SUMS.txt` (`scripts\verify_bundle.py`; a file
     that is not listed counts as a problem under `backend\`, `frontend\`, `scripts\`
     and `wheels\`, and is only mentioned elsewhere);
   * creates `.venv` inside the folder, or reuses one made with the same Python;
   * installs the bundled wheels with `--no-index --require-hashes` and without a pip
     cache (pip cannot reach a package index even if a network were present);
   * runs `python -m forai --version` as a check;
   * creates `forai.toml` from `forai.example.toml` if there is none.

   The `.bat` wrapper waits for a key press when it finishes and returns the installer's
   exit code; set `FORAI_NO_PAUSE=1` to run it unattended.
4. Edit `forai.toml`. At minimum set `data_dir` to a folder on the evidence volume, e.g.
   `data_dir = "E:/ForAI/data"`. See `docs/DEPLOYMENT.md` for every setting.
5. Start with `scripts\start-forai.bat`. A console window stays open while the workbench
   runs; the UI opens at `http://127.0.0.1:8765/`. `start-forai.bat --no-browser` starts
   it without opening a browser window. Only one workbench can run on a data directory;
   a second one stops with one sentence saying that another is already running on that
   data directory.

The installer and the application write only inside the bundle folder (`.venv`,
`forai.toml`, and the data directory if `data_dir` is left at its default, which is
`forai-data` inside the folder) and in the data directory you configure. The start
scripts set `PYTHONDONTWRITEBYTECODE`, so no compiled Python files are written into the
hash-checked source folders. Python and Windows may write their own caches or logs
elsewhere; that has not been examined. To remove the software, delete the folder. Case
data stays in the data directory until you delete it.

## 4. Ollama

1. Install Ollama with the staged installer.
2. **Before first use**, set these system environment variables for the account that runs
   Ollama (System Properties → Environment Variables), then restart Ollama:

   | Variable | Value | Why |
   | --- | --- | --- |
   | `OLLAMA_NO_CLOUD` | `1` | disables Ollama's cloud models and web features |
   | `OLLAMA_HOST` | *leave unset* | the default `127.0.0.1:11434` is loopback only; do not set `0.0.0.0` |
   | `OLLAMA_ORIGINS` | *leave unset* | the workbench calls Ollama from its backend, not from the browser |
   | `OLLAMA_MODELS` | optional folder | put model files on the large NVMe volume |
   | `OLLAMA_KEEP_ALIVE` | optional | how long a model stays loaded |

   The workbench never changes Ollama's configuration and never asks you to expose it.
3. In the workbench, open **Settings → Inference**, keep the endpoint
   `http://127.0.0.1:11434`, press **Test connection**, then choose the chat model and
   the embedding model.

### Models

Ollama normally downloads models itself, which an offline machine cannot do. Options:

* **Copy the model store.** On a connected machine with the same Ollama version, run
  `ollama pull <model>` for the chat model and for an embedding model, then copy the whole
  models directory (`%USERPROFILE%\.ollama\models` on Windows, `~/.ollama/models`
  elsewhere; it contains `blobs/` and `manifests/`) to the offline machine's models
  directory. `ollama list` on the offline machine should then show them.
* **Import a GGUF file.** Transfer the `.gguf` file, write a `Modelfile` containing
  `FROM ./model.gguf`, and run `ollama create <name> -f Modelfile`.

The specification names "Qwen4-35B-A3B" as the first chat model. Nothing in the workbench
depends on that name: whichever model `ollama list` shows can be selected. That model has
not been tested with this software (see `docs/KNOWN_LIMITATIONS.md`).

You also need an **embedding model** for semantic search (for example a multilingual
embedding model if the evidence is multilingual). Without one, full-text, keyword and
regular-expression search and chat over full-text retrieval still work.

## 5. Verify the installation

First, without a model: compare what this installation gives for files with known contents
with the right answers. It takes a few minutes and uses neither your cases nor `forai.toml`:

```
scripts\validate-forai.bat --record D:\Records\2025-06-02
```

`Every one of the ... comparisons made agreed.` is the expected end. Sign the page it writes
(`validation-record.html`) and keep it with the installation record. `docs/VALIDATION.md` has
the steps, what to do when something differs, what such a run does **not** show, and how to add
exports of your own tools.

With Ollama running and models present:

```
.venv\Scripts\python scripts\smoke_ollama.py --chat-model <name> --embedding-model <name>
```

This checks the endpoint policy, model discovery, remote-model markers, streaming, token
counts, a cited answer, a planted instruction, planted chat-template control tokens, structured output, cancellation (by timing
a follow-up request after the stream is closed), embeddings, whether the server refuses a
prompt and an embedding input that are too large (rather than shortening them without
saying so), and how the workbench's token estimate compares with the model's own count,
and writes `smoke_ollama_report.json` into the folder it is run from. Keep the report
with the workstation's installation record. Read the WARN lines: "oversized prompt"
means the server shortens prompts silently, "token estimate" below 1.0 means the
workbench under-counts for this model and the context window should be set generously.

The script has been run on Linux against Ollama 0.40.25, on a CPU, with toy random-weight
models and with one small real chat and embedding model (all checks passed), never with
a model of the intended size, never on a GPU and never on Windows (no Ollama server has been run on Windows at all). Until it has passed on the target
machine with the models you will use, behaviour with real models is unverified.

The install check that runs on the hosted Windows machine can be repeated on the
workstation. It needs PowerShell 7 (`pwsh`) and a copy of the repository for the script
itself, which is not part of the bundle; it uses port 8765 and 8799, creates one
synthetic case in the bundle's data directory and a `demo data` folder beside the bundle:

```
pwsh .github\scripts\windows-install-check.ps1 -Bundle "C:\ForAI"
```

How fast this workstation imports records, on the volume that will hold the cases:

```
.venv\Scripts\python scripts\measure_import.py --data-dir D:\ForAI-measure
```

It imports a synthetic chat export through the workbench's own import code (no model,
no server on a port), prints records per second beside the time the disk takes to flush
a write and the speed of SQLite alone, and removes what it wrote. The figures measured
so far are in `KNOWN_LIMITATIONS.md` ("Performance at case scale"); the hosted Windows
machine imported about 2,800 records a second (Linux: 3,100 to 4,500), with its virus
scanner's real-time protection off. Add `--rows 120000 --where --compare-wal` to see the rate
for each quarter of the import and where its time goes (looking for duplicates,
inserting, committing, between batches); that takes several minutes. If the workstation's figure is far lower still, look at real-time
scanning of the data directory before anything else; whether to exclude that folder is
a decision for whoever is responsible for the workstation, not something the workbench
does.

`python scripts\verify_bundle.py` can be run again at any time to confirm that the
installed program files still match `SHA256SUMS.txt`.

Then, in the UI: create a test case, import `samples\synthetic\data\messages.csv`, run a
search, build the semantic index, ask a question, and open **Audit Log → Verify**.

## Updating

Build a new bundle, verify and unpack it to a **new** folder, copy `forai.toml` across,
and start it. A case database written by an older version is migrated forward
automatically the first time the case is opened; export each case (`Cases → Export`)
before the first start of a new version, because databases are not migrated backwards
and an older version refuses a database written by a newer one.
