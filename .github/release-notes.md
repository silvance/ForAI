The workbench as one folder for a Windows workstation: unpack the archive and start `ForAI.exe`.
Nothing is installed, no Python has to be on the machine, and nothing is asked of a network.
`docs/WINDOWS_EXE.md` in the archive (and in the repository) has the steps; `CHANGELOG.md` says
what this version holds.

**What is new since 0.2.1**

* **The workbench can start Ollama itself.** With `start_ollama = true` in `forai.toml` beside
  `ForAI.exe`, it starts the installed `ollama.exe` where the endpoint in Settings is this
  machine's and nothing answers there, and ends it - with the processes it started for models -
  when the window is closed. The started server is told to listen on this machine only and to
  use no cloud, whatever the machine's environment says. An Ollama that runs already is used as
  it is and left running. Off as unpacked: without the key the workbench starts no program.
  Ollama and the models are still installed separately.
* **A job waits for a model server that is away** - restarting, busy, or on another machine
  that cannot be reached - for as long as the new setting *Wait for the model server in a job*
  says (120 seconds unless changed), and goes on by itself. A question on AI Analysis never
  waits.
* **No page waits for the model server any more.** With the server's machine away, every page
  that asked for the status had waited two seconds.
* Behind an encrypting proxy, an outage of the model server is said to be that, and is no
  longer taken as a model's refusal of a passage while embeddings are built.
* The count of records at the top of the page could stay at what it was before a very short
  import; it is asked again now.

No case database changes: a case made by 0.2.1 is opened as it is.

**What this version is for**

One Windows workstation that stands alone: the workbench, the browser and the model server
(Ollama) on the same machine. That is how it starts as it is unpacked, with no configuration:
it answers this machine only and asks a model server on this machine only.

A model server on another machine of an isolated network can be named, and the way to it can
be encrypted and checked against a laboratory's own certificate authority (`inference_ca_file`).
Both are switched off as unpacked. What a job and a page do when such a server is away is
new in this version and was measured and tried between two addresses of one development
machine, never across two machines and never with a Mac. `docs/DEPLOYMENT.md` has the steps
as far as they were run.

**Before you use it**

* Compare the SHA-256 of the archive with the `.sha256` file beside it, on the workstation:
  `powershell -Command "(Get-FileHash -Algorithm SHA256 ForAI-VERSION-windows-x64.zip).Hash"`.
  Then, in the unpacked folder, `ForAI.exe --check-files`.
* The model server (Ollama) and the models are not part of it. `docs/MODELS.md` says what each
  kind of work asks of a model.
* It is a program that nobody signed, and no Setup program. Windows (SmartScreen) or a virus
  scanner may ask about it or refuse it.
* Coming from an earlier version: unpack this one to a new folder and see "A later version" in
  `docs/WINDOWS_EXE.md`. The structure of a case's database is the one of 0.1.0 to 0.2.1.

**What has been tried, and what has not**

This archive was built on a hosted Windows Server machine from the commit of this release, and a
program used it there before it was published: the comparison of the files with their list, a
start, the refusal of a second copy, accounts, a model server that the program starts itself (a
stand-in in Ollama's place, gone with what it had started once the program was ended from
outside), and the validation run by the program itself. The tests of the same commit passed on
Windows and Linux.

With a real Ollama on Windows (0.40.25, its archive without an installer, no graphics card), a
program had the workbench - from the source, not this archive - start it in two runs on a hosted
machine: it listened on this machine alone, was told to use no cloud, and nothing of it was left
after the workbench had been ended from outside with a small model loaded. In the first of the
two runs one line of the smoke test failed (an empty structured reply of the small model); why
is not established (`docs/KNOWN_LIMITATIONS.md`, "A model server that the workbench starts").

No person has started it with a double click on a screen. It has not been run on Windows 10 or
11, on a workstation, beside a laboratory's virus scanner, beside Ollama as its installer sets
it up, and not with a model of the size meant for casework. The workbench has **not** been
validated for casework: everything a model writes is a lead to check against the records,
never a finding.
