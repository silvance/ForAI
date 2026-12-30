# The folder with ForAI.exe

A second way to put the workbench on a Windows workstation, beside the offline bundle of
`docs/OFFLINE_INSTALL.md`: one folder that holds the program with its own Python inside. Nothing
is installed, no Python has to be on the machine, and nothing is asked of a network. An examiner
starts it with a double click.

As it is unpacked it is the workbench for this one machine: it answers this machine only
and asks a model server on this machine only. Anything else is a setting that is switched
off (`docs/DEPLOYMENT.md`).

It is the same workbench. What differs is how it gets there and what can be looked at afterwards
(see "This folder or the offline bundle" below). The model server (Ollama) and the models are
not part of it, as they are not part of the bundle: `docs/DEPLOYMENT.md`.

> **Status – what has been tried.** On every push a hosted Windows Server machine builds the folder with
> `exe/build.py` and a program uses it (`.github/scripts/exe-check.py`): the version, the
> comparison of the files with their list (also with a file missing, changed and added), a start
> with the page served from the program's own files and the data beside the program, the refusal
> of a second copy and of a wrong configuration value, the first account, a new password, a
> model server that the program starts itself (a stand-in in Ollama's place, which is gone with
> what it started once the program is ended from outside), the
> validation run by the program itself, and what Windows shows as the program's description,
> version and icon. The first such run: 928 files, 65 MiB (29 MiB as an archive), built with
> Python 3.12.10; every step passed, and all 676 comparisons of the validation run agreed. The
> run with the icon, the version and the importer of LITMUS's export: 929 files, and all 695
> comparisons agreed. A build for Linux, which is not the product, went through the same check
> on the machine this was developed on, not on every push.
>
> **What has not been tried.** A double click, the window, and the browser that the program opens:
> no person has started it on a screen. Windows 10 or 11, and any workstation. What Windows
> (SmartScreen) or a virus scanner of a laboratory says about a program that nobody signed. An
> archive carried from one machine to another. Treat the first start on the workstation as a test
> of these instructions, and report problems.

## 1. Get the archive, and its hash

The folder is built on a Windows machine that has a network, by `exe/build.py` (see "How it is
built"). Two ways to have one:

* **Build it yourself**, on a connected Windows machine with Python 3.12 and Node.js 22, from a
  checkout of the source you have reviewed. This is the way that lets you say what is inside.
* **Take the archive kept with a run of the project's `exe` check** (GitHub, Actions, the run of
  the commit you want, "ForAI-windows-x64"). It was built by the same script on a hosted machine
  from that commit.
* **Take the archive of a release** (GitHub, Releases). It is the archive of such a run, published
  by the run itself after it had used the program, and only where the tests of the same commit
  had passed; the release names the commit by its tag. A release is never replaced: a later
  version gets its own.

Either way you have `ForAI-VERSION-windows-x64.zip` and, beside it, a file ending in `.sha256` with
the SHA-256 of the archive. Write that value down on the machine that built or downloaded it.

## 2. Carry it across and check the copy

On the workstation:

```
powershell -Command "(Get-FileHash -Algorithm SHA256 ForAI-0.3.0-windows-x64.zip).Hash"
```

The value must be the one you wrote down (Windows shows it in capital letters). If it is not, the
archive is not the one that was built: do not use it.

Unpack the archive to a folder **that your account may write to**, and not under `Program Files`:
for example `D:\ForAI`. Then, in a command prompt in that folder:

```
ForAI.exe --check-files
```

| You should see | If not |
| --- | --- |
| `All N files of files.sha256 are in ... and are as listed` | The sentence names what is missing, changed or added. Unpack the archive again. If it says the same then, the archive is not as it was built |

This compares the unpacked copy with the list that came in the same archive. It finds a copy that
is incomplete or damaged. It cannot show that nobody changed the folder on purpose - whoever can
change a file can change the list - which is why the hash of the archive is compared first, with
a value that came another way.

## 3. Configure it (optional)

Without a configuration the workbench listens on `127.0.0.1:8765` for one examiner on this
machine and keeps its data in the folder `forai-data` beside `ForAI.exe`.

To change that, copy `forai.example.toml` to `forai.toml` **in the same folder as `ForAI.exe`**
and edit it; every key is described there and in `docs/DEPLOYMENT.md`. Set at least

```
data_dir = "E:/ForAI/data"
```

to a folder on the fastest local volume, outside the program's folder: cases are written there,
and a later version of the program can then be unpacked beside the old one without moving them.
A value the workbench cannot use ends the start with one sentence that names it.

The program can start Ollama on this machine itself, so that nobody has to before a model is
asked:

```
start_ollama = true
```

It then starts the installed `ollama.exe` (found in a folder of `PATH` or where Ollama's
installer puts it; `ollama_program` names another) where the endpoint in Settings is this
machine's and nothing answers there, tells it to listen on this machine only and to use no
cloud, and ends it - with the processes it started for models - when the window is closed.
An Ollama that runs already is used as it is and left running. The window says at the start
that the key is on, and **Settings → Workstation policy** what came of it. Ollama and the
models are still installed separately: the folder holds neither
(`docs/DEPLOYMENT.md`, "The workbench starts Ollama itself").

## 4. Start it

Double-click `ForAI.exe`.

| You should see | If not |
| --- | --- |
| A window with `Starting ForAI Workbench. Close this window to stop it.`, then the version, the data directory and `address: http://127.0.0.1:8765/` | `ForAI Workbench was not started.` is followed by the reason and what to do; the window stays until you press Enter |
| The page of the workbench in the default browser | Open the address shown in the window yourself |

The window **is** the workbench: closing it, or Ctrl+C in it, stops the server. Before the first
start, Windows may show "Windows protected your PC" or ask whether to run a program of an unknown
publisher: the program is not signed (see "What it is not"). Whether to allow it is your
laboratory's decision; the hashes above are what tells you that it is the program that was built.

## Commands

Run in a command prompt in the program's folder. Where the offline bundle's documents say
`scripts\start-forai.bat`, this folder has `ForAI.exe` with the same options.

| Command | What it does |
| --- | --- |
| `ForAI.exe` | starts the workbench and opens the page in the default browser |
| `ForAI.exe --no-browser` | starts it without opening a browser |
| `ForAI.exe --config FILE` | uses another configuration than `forai.toml` beside the program. A relative path is taken from the folder the command is run in |
| `ForAI.exe --first-account SIGN-IN-NAME` | makes the first account, an administrator, and ends (`accounts = true`; `docs/DEPLOYMENT.md`) |
| `ForAI.exe --reset-password SIGN-IN-NAME` | sets a new password for an account and ends (the workbench must be stopped) |
| `ForAI.exe --check-files` | compares the files of the folder with `files.sha256` (step 2) |
| `ForAI.exe --validate` | the validation run of a laboratory, by this program and of this program (below) |
| `ForAI.exe --version` | the version |

## The validation run

`docs/VALIDATION.md` describes the run: known-answer files are imported, searched, exported and
compared with their right answers, twice, and a record is written. In this folder it is

```
ForAI.exe --validate --new-record
```

which writes the record into a new folder under `validation-records` beside the program. What
follows `--validate` is what `scripts\validate.py` takes (`--record DIR`, `--local DIR`,
`--model ...`). The server the run starts is this program itself; the record names it by the
SHA-256 of `ForAI.exe` and of `files.sha256`, and gives the versions of Python and the packages
inside it. The run "agreed" or "did not agree": it does not make the workbench validated, and what
it does not show stands in the record.

## A later version

Unpack the new archive to a **new** folder and check it (step 2). Stop the old program. If
`forai.toml` names a `data_dir` outside the program's folder, copy `forai.toml` into the new
folder and start the new program: it uses the same data, and upgrades a case when it is opened.
If the data lies in `forai-data` beside the old program, move that folder (and `forai.toml`)
into the new one first. Make a copy of the data directory before the first start of a new
version: an upgraded case cannot be opened by the older one. Keep the old folder until the new
one has been used.

## What the folder holds

| Name | What it is |
| --- | --- |
| `ForAI.exe` | the program that starts everything: PyInstaller's starter with the start script of `exe/entry.py`. Windows shows it with the workbench's icon, and under Properties, Details as "ForAI Workbench" with its version |
| `_internal` | Python itself (`python312.dll`, its standard library), the locked packages, the workbench's own modules as compiled Python in one archive, its SQL migrations, the built user interface (`frontend/dist`), the validation script and its files with known answers |
| `docs` | this document, the user guide, the deployment guide, the known limitations, the validation procedure, the threat model |
| `licenses` | the licence texts that Python, the packages inside and PyInstaller come with |
| `forai.example.toml` | every configuration key with its default |
| `files.sha256` | the SHA-256 of every other file of the folder |
| `README.txt` | the first steps, in short |

What you add is yours and is not compared by `--check-files`: `forai.toml`, `forai-data`,
`validation-records`.

## How it is built

`exe/build.py` runs PyInstaller (a build tool, locked in `backend/requirements-exe.lock.txt`; no
part of what runs) with the Python that runs the script, for the system it runs on:

```
cd frontend && npm ci && npm run build && cd ..
python -m pip install --require-hashes -r backend\requirements.lock.txt -r backend\requirements-exe.lock.txt
python exe\build.py --zip
```

Use a Python that has nothing else installed (a new virtual environment). The script refuses to
build when a locked package is missing or has another version, and refuses a result that holds a
module of anything but Python itself, the locked runtime packages and the workbench - the tools
for building and testing are kept out by name. The result is `dist-exe\ForAI` and, with `--zip`,
the archive and its `.sha256` beside it.

The process that reads a PDF is `ForAI.exe` started once more (there is no `python.exe` in the
folder to run a script with). It runs the script of `_pdf_child.py` and nothing of the workbench,
as in the bundle (`docs/DECISIONS.md` D-30, D-38).

## This folder or the offline bundle

| | The folder with ForAI.exe | The offline bundle |
| --- | --- | --- |
| On the workstation before | nothing | Python 3.12, installed by its installer |
| To start | double-click `ForAI.exe` | `scripts\install-offline.bat` once, then `scripts\start-forai.bat` |
| The workbench's own code | compiled, inside `_internal`; not readable as text there | Python source files, readable, each with its hash in `SHA256SUMS.txt` |
| Checking the copy | `ForAI.exe --check-files` (the program checks its own folder) and the hash of the archive | `scripts\check-bundle.bat` (needs no Python and runs nothing of the bundle), then `verify_bundle.py` |
| A record of the installation to sign | none is written; the validation record names the program by its hashes | `installation-record` (`docs/OFFLINE_INSTALL.md`) |
| The same source gives the same files | not shown: two builds were not compared byte by byte | yes, tested on every push |
| Python and SQLite | the ones of the machine that built it, inside the folder | the ones installed on the workstation |

A laboratory that has to say exactly which source runs, or that keeps a signed installation
record, is served by the bundle. A workstation on which nothing may be installed, or an examiner
who needs to start it without a procedure, is served by this folder.

## What it is not

* **Not signed.** No certificate was available. Windows shows the publisher as unknown, and
  SmartScreen may hold the first start back.
* **Not an installer, and there is none.** A folder that is unpacked and run was what was asked
  for (`docs/DECISIONS.md` D-38). Nothing is written outside the folder, the data directory and the folder
  for temporary files: no registry entry, no Start menu entry, no service. To remove it, delete
  the folder (and the data, if it is to go).
* **Not one file.** The program needs `_internal` beside it; a copy of `ForAI.exe` alone does not
  start.
* **Not more trustworthy than its build.** The folder holds what the building machine's Python
  and packages were. Build it from source you have looked at, on a machine you trust, or compare
  what you were given with a build of your own.
