# Offline installation

The workbench is meant to run on a workstation with no route to the internet. Everything
it needs is prepared on a connected machine, checked, and carried across.

> **Status.** The bundle builder and the hash-checked install have been exercised on Linux
> (including downloading the Windows wheel set). The Windows scripts (`*.bat`, `*.ps1`)
> were written for Windows 10/11 with PowerShell 5.1 but **have not yet been run on a
> Windows machine**. Treat the first Windows installation as a test and report problems.

## What you need to stage

| Item | Where it comes from | Notes |
| --- | --- | --- |
| ForAI offline bundle | built with `scripts/build_offline_bundle.py` (below) | source, built UI, Python wheels, docs |
| Python 3.12 (64-bit) installer | python.org, "Windows installer (64-bit)" | 3.11 – 3.13 work; build the bundle for the version you install |
| Ollama for Windows installer | ollama.com download page | verify the publisher signature before transfer |
| Model files | see "Models" below | several GB each |

Record the SHA-256 of each item on the connected side and check it again after transfer.

## 1. Build the bundle (connected machine)

Requirements: Git, Python 3.11+, Node.js 20+ with npm.

```
git clone <repository> forai && cd forai
cd frontend && npm ci && npm run build && cd ..
python scripts/build_offline_bundle.py --target windows --python-version 3.12 --zip
```

* `npm ci` installs exactly the versions in `frontend/package-lock.json`. Node.js is
  needed only here; the offline machine never runs it.
* Python dependencies are downloaded as wheels for the *target* platform with
  `pip download --require-hashes`: a file whose SHA-256 is not in
  `backend/requirements.lock.txt` is rejected.
* The result is `offline-bundle/` (and `offline-bundle.zip`) with a `SHA256SUMS.txt`
  covering every file. The script prints the hash of the zip; write it down.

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
   * verifies every file against `SHA256SUMS.txt`;
   * creates `.venv` inside the folder;
   * installs the bundled wheels with `--no-index --require-hashes` (pip cannot reach a
     package index even if a network were present);
   * creates `forai.toml` from `forai.example.toml`.
4. Edit `forai.toml`. At minimum set `data_dir` to a folder on the evidence volume, e.g.
   `data_dir = "E:/ForAI/data"`. See `docs/DEPLOYMENT.md` for every setting.
5. Start with `scripts\start-forai.bat`. A console window stays open while the workbench
   runs; the UI opens at `http://127.0.0.1:8765/`.

Nothing is written outside the bundle folder and the data directory. To remove the
software, delete the folder. Case data stays in the data directory until you delete it.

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

With Ollama running and models present:

```
.venv\Scripts\python scripts\smoke_ollama.py --chat-model <name> --embedding-model <name>
```

This checks model discovery, streaming, context settings, structured output, cancellation
and embeddings against the real server and writes `smoke_ollama_report.json`. Keep the
report with the workstation's installation record. Until this has passed on the target
machine, behaviour with real models is unverified.

Then, in the UI: create a test case, import `samples\synthetic\data\messages.csv`, run a
search, build the semantic index, ask a question, and open **Audit Log → Verify**.

## Updating

Build a new bundle, verify and unpack it to a **new** folder, copy `forai.toml` across,
and start it. Case databases are migrated forward automatically on first open; export
each open case (`Cases → Export`) before the first start of a new version, because
databases are not migrated backwards.
