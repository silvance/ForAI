# Offline installation

The workbench is meant to run on a workstation with no route to the internet. Everything
it needs is prepared on a connected machine, checked, and carried across. This document is the
procedure: numbered steps, what you should see at each, and what to do if you do not. At its end
there is a record to complete, sign and keep. `docs/VALIDATION.md` goes on from there in the
same way.

> **Status – what has been tried.** On a hosted Windows Server machine (GitHub Actions, on every
> push) the project's check builds the Windows bundle into a folder with a space in its name and then
> goes through the steps below in their order (`.github/scripts/windows-install-check.ps1`): it
> takes the sentences you should see from the tables in this document and looks for them in what the
> scripts print. On Linux: the steps under "On Linux", by hand, in a folder with a space in its name.
>
> **What has not been tried.** Windows 10 or 11, and any workstation: the Windows machine was a
> hosted server image with a network connection (pip ran with the package index disabled, which is
> not the same as a machine with no network). It has a Python before the installation; that the
> first check needs none is tried there by hiding it. No bundle was carried from one machine to
> another. Ollama was never run on Windows, and no GPU was available anywhere. Treat the first
> installation on the workstation as a test of these instructions, and report problems.

## What you need to stage

| Item | Where it comes from | Notes |
| --- | --- | --- |
| ForAI offline bundle | built with `scripts/build_offline_bundle.py` (below) | application source, built UI, Python wheels, scripts, docs, synthetic samples, the files with known answers for a validation run. The automated test suite is not included |
| Python 3.12 (64-bit) installer | python.org, "Windows installer (64-bit)" | the application needs Python 3.11 or newer; the bundle's wheels fit exactly one Python version, so build the bundle for the version you install (`--python-version`, default 3.12) |
| Ollama for Windows installer | ollama.com download page | verify the publisher signature before transfer |
| Model files | see "Models" below | several GB each |

## What protects the bundle, and what does not

There are three checks, and they are worth different things:

| Check | Made with | Shows | Does not show |
| --- | --- | --- | --- |
| the SHA-256 of `offline-bundle.zip` against the page printed when it was built (step 5) | `Get-FileHash`, a command of Windows | that the archive is, bit for bit, the one that was built | anything, if the value came on the same medium as the archive |
| `scripts\check-bundle.bat` (step 6) | Windows PowerShell 5.1, which Windows has. No Python | that the unpacked files are those of the list `SHA256SUMS.txt`: none changed, missing, or added where it could be run | that the list, or this script, is the one that was built. **Whoever changes a file and its line in the list is not noticed** - unless you compare the list's own SHA-256 with the printed one, or give it with `-ListSha256` |
| `scripts\verify_bundle.py` (at the end of step 8, for the record; on Linux; and any time later) | Python | the same as `check-bundle.bat`: the same rules, in the same words | the same |

So the anchor is the printed page: carry it by another way than the bundle. If you carry a folder
instead of the archive, compare the SHA-256 of `SHA256SUMS.txt`, `scripts\check-bundle.bat` and
`scripts\check-bundle.ps1` with the page (with `Get-FileHash`) before you run step 6.

What counts as a problem: a listed file that is missing or changed; a file, or a link to a folder,
that is not listed under `backend`, `frontend`, `samples`, `scripts` or `wheels` (what is there can
be run or installed); at the top of the folder and under `docs`, a file that is not listed, unless its name
ends in `.toml`, `.json`, `.txt`, `.md`, `.log`, `.pdf` or `.csv` (`powershell.exe`, `version.dll`, `uvicorn.py`,
`py.pyw`, a shortcut: Windows looks in the current folder first when a command is typed, which endings it
runs is a list of the machine, and Explorer does not show the ending of a shortcut); a line of the list that is not a hash and a name, that names
something outside the folder (`..\`, a drive letter, an absolute path), holds other characters than the
builder puts into a name, or names a file a second time; a list that names
another number of files than `BUNDLE_MANIFEST.json` says, because it was cut; a `BUNDLE_MANIFEST.json`
that is not, to the byte, in the form the builder writes. Line ends of Windows or
of Linux in the list are both accepted. A file with one of those endings that is not listed is only mentioned:
your `forai.toml`, notes you saved; keep anything else outside the folder of the bundle. So is a folder the bundle does not have, once and without looking
into it: `.venv`, `forai-data`, `installation-records`. How many things there are in the folder that are not
of the bundle stands behind the number of problems. In names, characters other than those from space to `~` are
written out, as in `[U+00AD]`. **`.venv` is not checked by anything, before the installation or after
it.** The exit code is 0 for no problem, 1 for at least one, 2 if the check could
not be made.

## On the connected machine

Requirements: Git, Python 3.11+ **with pip**, Node.js 20+ with npm. The builder calls
`python -m pip download`, so run it with an ordinary Python installation or a `venv`
environment; an environment created by `uv` has no pip and the builder stops with a
message saying so.

| Step | What you do | What you should see | If not |
| --- | --- | --- | --- |
| 1 | `git clone <repository> forai`, `cd forai\frontend`, `npm ci`, `npm run build`, `cd ..` - for an update, `git pull` instead of the clone and the rest again | the folder `frontend\dist` | read npm's message; it needs the network and Node.js 20 or newer |
| 2 | `python scripts\build_offline_bundle.py --target windows --python-version 3.12 --zip` | `bundle written to ...`, `SHA-256 of offline-bundle.zip: ...`, `SHA-256 of SHA256SUMS.txt: ...` | the builder says in one sentence what is missing, and leaves `BUNDLE_INCOMPLETE.txt` in the folder: do not use it. A line that begins with "not as in that commit" names a file you changed: for casework, build from an unchanged checkout |
| 3 | print `offline-bundle-hashes.txt`, which stands beside the archive. For the Python installer, and Ollama's and the models if you use them: `Get-FileHash <file>` in PowerShell, and write the value on the page. Date and sign it | the two values of step 2 on the page | build again |
| 4 | carry the archive and the installers across by your laboratory's procedure for moving software onto the forensic network (write-once media, scanned and logged), and the page separately | | |

What the builder does, and what to know of it:

* `npm ci` installs exactly the versions in `frontend/package-lock.json`. Node.js is
  needed only here; the offline machine never runs it. The builder refuses an interface that is
  older than its sources, and to run without one unless `--allow-missing-ui` is given.
* Python dependencies are downloaded as wheels for the *target* platform with
  `pip download --require-hashes`: a file whose SHA-256 is not in
  `backend/requirements.lock.txt` is rejected. Lock entries that apply only to another
  operating system or Python version are decided for the target machine, not for the
  machine running the builder, and the builder then checks that the downloaded wheels
  need nothing that is missing; if they do it fails rather than produce a bundle that
  would not install.
* `BUNDLE_MANIFEST.json` in the bundle says what it was built from: the version of the workbench, the
  commit and the files that differ from it, the platform and Python version, the hashes of the two
  lock files, each wheel with its version and hash, and a hash over the built interface. It names neither the
  building machine nor its user or folders, and holds no time. In a git checkout, files that git ignores are left out.
* **The built interface is not part of the commit.** `frontend/dist` is made by npm and ignored by git, so that
  an interface somebody altered after it was built is not among "the files that differ". The builder says so,
  the manifest too, and both give one SHA-256 over its files (over the lines `<SHA-256>  <name>`, sorted by
  name, names from `frontend/dist`), which also stands on the page to print. To make sure of the interface, clone the
  commit into a new folder on a machine of your own, run steps 1 and 2 there and compare that value. With
  another version of Node.js or npm it can differ without anybody having altered anything; use the same.
* **The same checkout gives the same bundle.** Two builds from one checkout on one Linux machine, into two
  folders, gave the same `SHA256SUMS.txt` and the same archive, bit for bit; the Windows check compares two
  builds as well. The line ends of text files do not depend on the settings of git, and the
  archive holds no times and is not compressed. It can still differ between machines, for
  two reasons: the interface is built by the Node.js and npm of that machine, and pip chooses among the
  wheels the lock file permits; a build on Windows was not compared with one on Linux. The name
  of the output folder stands in the archive, so keep `--output`'s last part the same.
* The output folder is cleared first, but only if it holds nothing except a bundle: every file in it, at any
  depth, has to be named in the `SHA256SUMS.txt` that is there and to have the contents listed there. Otherwise
  the builder names the first file that is not of the bundle, and changes nothing: there may be cases in a
  folder in which the workbench was installed. An empty folder that somebody made in it counts as well.
  That holds too for a bundle that was not finished,
  or was built before this rule, if its list does not say all of that; remove such a folder yourself.
* The page `<output>-hashes.txt` is replaced only if it is one the builder wrote on which nothing was filled in, and
  with `--zip` `<output>.zip` only if that page beside it gives its SHA-256.
* Once an archive was built, build with `--zip` every time, or remove the archive first: without `--zip` the
  page would be written anew and the archive of the earlier build would stay beside a page that is not its
  own, so the builder stops and changes nothing.
* A file whose name holds other characters than those from space to `~` stops the builder.
* Other targets: `--target linux`, `--target linux-arm64`, `--target macos-arm64` (for a
  future Apple Silicon machine). `--platform <pip tag>` (repeatable) overrides the preset. A bundle for
  Windows is for one platform, `win_amd64` or `win_arm64`: the installer there takes no other.

## On the offline workstation

Commands are typed in Windows PowerShell; a `.bat` file can be double-clicked instead (it waits for a
key at its end; set `FORAI_NO_PAUSE=1` to run it unattended). In the table `VALUE` is the SHA-256 of
`SHA256SUMS.txt` on the printed page, and `...` stands for what differs from machine to machine.

| Step | What you do | What you should see | If not |
| --- | --- | --- | --- |
| 5 | `Get-FileHash offline-bundle.zip`, and the same for the Python installer. Then unpack the archive to a short path that is not synchronised to a cloud, e.g. `Expand-Archive offline-bundle.zip -DestinationPath C:\ForAI`; the folder `C:\ForAI\offline-bundle` is "the folder" below | the values on the printed page (small and capital letters are the same) | do not unpack or run it. Copy it again; if it still differs, find out why before anything else |
| 6 | in the folder: `scripts\check-bundle.bat -ListSha256 VALUE` | `... files listed, 0 problem(s)`, `Every file is as the list says. The list has the SHA-256 that was given.` Without the value it shows the one to compare with the page. In a folder just unpacked nothing follows the number of problems: there is nothing in it that is not of the bundle | each problem has a line. Remove the folder and unpack again; if it is the same, treat the archive as in step 5. If the check says `thing(s) in this folder are not of the bundle`, they are named above that line, each after `note:`: do not go on before you know what they are and who put them there, also with 0 problems. A `forai.toml` or `.venv` that is there before the installation would be used by it. If no line about listed files appears, nothing was checked: see "If the scripts do not run" |
| 7 | install Python with the staged installer ("Install for all users" and the `py` launcher are recommended; adding it to PATH is not required). Then `py -3.12 --version` | `Python 3.12...` | install the version `BUNDLE_TARGET.txt` names, 64-bit; the wheels fit no other |
| 8 | `scripts\install-offline.bat -ListSha256 VALUE` | `Using 64-bit Python ...`, `... files listed, 0 problem(s)`, `Creating virtual environment...`, `The installation record is in ...`, `Every one of the ... comparisons made agreed.`, `Installation finished.` | it stops at the first thing that is wrong and says it in one sentence after `ERROR:`. If a first installation says `Reusing the existing virtual environment.` or `forai.toml was there before this installation and is kept`, the folder was not empty before: remove it and go back to step 5. **Nothing looks into a `.venv` that is there: a complete one that somebody planted is used, and what is in it runs.** The installer refuses only one without an environment in it; that there is none is seen in step 6 |
| 9 | open `forai.toml` in the folder with a text editor and set `data_dir` to a full path on the evidence volume, e.g. `data_dir = "E:/ForAI/data"`. `docs\DEPLOYMENT.md` has every setting | | left as it is, the cases go into `forai-data` inside the folder |
| 10 | `scripts\start-forai.bat`; the console window stays open while the workbench runs | `Starting ForAI Workbench. Close this window to stop it.` and the workbench in the browser at 127.0.0.1:8765, which asks for the examiner | the window gives the reason in one sentence. `already running on the data directory` means that another copy uses the same `data_dir` |
| 11 | a validation run, by the steps of `docs\VALIDATION.md`: `scripts\validate-forai.bat --record D:\Records\2025-06-02` | `Every one of the ... comparisons made agreed.` | "When something differs" there. Not for casework until it is explained |
| 12 | only if you use a language model: "Ollama and models" below | what is said there | the workbench can be used without one |
| 13 | open `installation-record.html` in the folder step 8 named, compare the SHA-256 in it with the one step 8 printed, print it, fill in the lines at the end and sign. Keep it with the page of step 3 and the record of step 11 | | the two files do not belong together; run step 8 again, which writes a new record |

What the installer does (step 8), in this order: makes the check of step 6 once more, with the same
`check-bundle.ps1`, before it uses anything that stands in the bundle; refuses a folder `.venv` that holds no
Python environment; finds the 64-bit Python named in
`BUNDLE_TARGET.txt` (through the `py` launcher, or the interpreter given with
`-Python <path to python.exe>`); creates `.venv`
inside the folder if there is none, or reuses one made with the same Python; installs the bundled wheels with
`--no-index --require-hashes` and without a pip cache (pip cannot reach a package index even if a
network were present); asks the program for its version; creates `forai.toml` from
`forai.example.toml`, or says that there was one and keeps it; writes the installation record, for which
`verify_bundle.py` looks at the files again. It returns 0 only if all of
that went well. `-Record <folder>` puts the record elsewhere, `-NameMachine` puts the machine's name
into it.

The installer and the application write only inside the bundle folder (`.venv`,
`forai.toml`, `installation-records`, `validation-records`, and the data directory if `data_dir` is left
at its default) and in the data directory you configure. No compiled Python files are written into the
hash-checked folders by the scripts of the bundle. Python and Windows may write their own caches or logs
elsewhere; that has not been examined. To remove the software, delete the folder. Case
data stays in the data directory until you delete it.

### If the scripts do not run

Windows may refuse them: a policy that permits only signed scripts applies in spite of
the `-ExecutionPolicy Bypass` in the `.bat` files, and one that restricts the language of PowerShell stops
`check-bundle.ps1` at its first step. The scripts are not signed. That is for whoever administers the workstation
to decide; do not work around it. Step 5 needs no script and is the stronger check.

### The installation record

`installation-record.json`, and `installation-record.html` for people, which holds the hash of the first. They
hold what the program that wrote them compared itself, at that time: the list with the value given, if one was
given; the files of the bundle with the list; the installed packages with the wheels, by name and version (`pip` and `setuptools`, which Python itself puts
into an environment, are named there as not compared);
the version the program answers with. Beside that: whether `.venv` and `forai.toml` were made by this
installation or were there before it and kept; what the manifest says of the bundle, the versions
of Python and of the operating system, and what is in the folder that is not of the bundle. What a person
did stands nowhere until you write it into the lines at the end:

```
Machine (inventory number)
SHA-256 of the archive, compared with the page printed when it was built
Checked with check-bundle before anything was installed (date, outcome)
Python installer: version, SHA-256, compared with what
data_dir set to, and who may read that folder
Validation run: folder of its record, outcome
Ollama and models, if used: versions, SHA-256
Differences, and what was decided
Installed by (name, function)
Date
Signature
```

The record itself says what it does not show. It is no statement that the installation is fit for
any use: that is decided by your laboratory. An installation that did not come to its end writes none.

## Ollama and models

1. Compare the installer with its hash (as in step 5), then install Ollama with it.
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

   **Where the workbench is to start Ollama itself** (`start_ollama = true` in
   `forai.toml`; `DEPLOYMENT.md`, "The workbench starts Ollama itself"): the server it
   starts is told to use no cloud and to listen on this machine only, whatever the first
   two variables say; `OLLAMA_MODELS` and `OLLAMA_KEEP_ALIVE` are taken from the system as
   they are. Ollama's installer registers its application to start when you sign in
   (Ollama's documentation; Task Manager → Startup apps → `ollama` → Disable turns that
   off), and that application runs a server of its own: while it does, the workbench finds
   that server, uses it and starts nothing, and the table above is what configures it.
3. In the workbench, open **Settings → Inference server**, keep the **Base URL**
   `http://127.0.0.1:11434`, press **Test connection**, then choose the **Chat model** and
   the **Embedding model** - and, if pictures are to be described, the **Model for pictures**
   (only a model that reports that it takes pictures is given one).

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

### Verify the installation with a model server

With Ollama running and models present:

```
.venv\Scripts\python scripts\smoke_ollama.py --chat-model <name> --embedding-model <name>
```

Add `--vision-model <name>` for the model that would be given pictures: the check then asks
whether the server says of that model that it takes pictures, and gives it a red and a blue
picture that the check makes itself.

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

## Looking at the installation again

`scripts\check-bundle.bat` can be run again at any time to see that the program files are still those of the
list. If it names files in folders called `__pycache__`, somebody started a program of the
folder by hand with Python; delete these folders and check again.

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

The install check that runs on the hosted Windows machine can be repeated on the
workstation. It needs PowerShell 7 (`pwsh`) and a copy of the repository for the script
itself, which is not part of the bundle; it uses port 8765 and 8799, creates one
synthetic case in the bundle's data directory and a `demo data` folder beside the bundle:

```
pwsh .github\scripts\windows-install-check.ps1 -Bundle "C:\ForAI\offline-bundle"
```

Then, in the UI: create a test case, import `samples\synthetic\data\messages.csv`, run a
search, build the semantic index, ask a question, and open **Audit Log**, **Verify log and records**.

## Updating an installation that has cases

The new version goes into a **new** folder. What is replaced is the program; what is kept is the data
directory with the cases, and `forai.toml`. The old folder stays as it is until the last step.

| Step | What you do | What you should see | If not |
| --- | --- | --- | --- |
| U1 | in every case, open **Evidence**: let running imports finish; resume those that were interrupted, or withdraw the dataset | no import that is running, interrupted or failed | **an import that was interrupted under an earlier version of its importer cannot be resumed after the update.** The dataset then has to be withdrawn and the file imported again. `CHANGELOG.md` names the importers whose version changed |
| U2 | in every case, open **Audit Log**, press **Verify log and records**, and write down the number and hash of the head. Then **Cases**, **Export** | `No problems found.` | do not update before it is explained: afterwards nobody can tell what the update did |
| U3 | close the window of the workbench, and copy the whole data directory to another place | | a database is never migrated backwards: this copy is the only way back to the old version |
| U4 | steps 1 to 8 with the new bundle, in a new folder | as there | as there; the old installation is untouched and can be started again |
| U5 | copy `forai.toml` from the old folder over the one in the new folder. `data_dir` must be the full path of the existing data directory. If it was left at `forai-data`, that is the folder `forai-data` *inside the old folder*: write its full path | | the new version starts with no cases: it looks at an empty data directory. Stop it and correct `data_dir`; nothing is lost |
| U6 | `scripts\start-forai.bat` in the new folder | `Starting ForAI Workbench. Close this window to stop it.`, and every case in the list under **Cases** | `already running on the data directory`: the old one still runs. For a list without the cases see U5 |
| U7 | open every case, which brings its database to the new version, and repeat U2 | `No problems found.`, and in the log the entry with the number and hash you wrote down | keep both folders and the copy, and do not go on with the case |
| U8 | steps 11 and 13 in the new folder: a new validation run, a new record | as there | as there |
| U9 | when everything agreed, remove the old folder - **not if the data directory is inside it** | | |

An older version refuses a database written by a newer one. To go back, stop the new version, put the copy of U3
in the place of the data directory, and start the old folder; what was done since is lost.

The Windows check goes through U3 to U8 with the same version twice. That a case written by an earlier version
opens and verifies is tried by the test suite with one stored case, on Windows and Linux; a whole update from
one version to another was not tried.

## On Linux

The same steps with other commands; there is no installer script. `VALUE` is again the SHA-256 of the list on the
printed page. This is how it was tried, with Python 3.12:

```
sha256sum offline-bundle.zip                                    # step 5
unzip offline-bundle.zip && cd offline-bundle
sha256sum SHA256SUMS.txt && sha256sum --check --quiet SHA256SUMS.txt   # step 6, without Python
python3.12 -I scripts/verify_bundle.py --list-sha256 VALUE      # step 6, also what is not listed
ls -d .venv forai.toml                                          # step 8: neither may be there yet
python3.12 -I -m venv .venv
.venv/bin/python -I -m pip install --no-index --find-links wheels --require-hashes --only-binary=:all: \
    -r backend/requirements.lock.txt
cp forai.example.toml forai.toml
.venv/bin/python -I scripts/installation_record.py --new-record --list-sha256 VALUE \
    --environment made --configuration made
scripts/start-forai.sh                                          # step 10
scripts/validate-forai.sh                                       # step 11
```
