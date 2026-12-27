The workbench as one folder for a Windows workstation: unpack the archive and start `ForAI.exe`.
Nothing is installed, no Python has to be on the machine, and nothing is asked of a network.
`docs/WINDOWS_EXE.md` in the archive (and in the repository) has the steps; `CHANGELOG.md` says
what this version holds.

**What this version is for**

One Windows workstation that stands alone: the workbench, the browser and the model server
(Ollama) on the same machine. That is how it starts as it is unpacked, with no configuration:
it answers this machine only and asks a model server on this machine only.

A model server on another machine of an isolated network can be named, and since this version
the way to it can be encrypted and checked against a laboratory's own certificate authority
(`inference_ca_file`; without it an encrypted address is checked against the public
authorities, and the check cannot be switched off). Both are switched off as unpacked. That
arrangement was run on one development machine, never across two and never with a Mac, and
nothing in this version was measured or arranged for use over a local network: that is the
work of a later version. `docs/DEPLOYMENT.md` has the steps as far as they were run.

**Before you use it**

* Compare the SHA-256 of the archive with the `.sha256` file beside it, on the workstation:
  `powershell -Command "(Get-FileHash -Algorithm SHA256 ForAI-VERSION-windows-x64.zip).Hash"`.
  Then, in the unpacked folder, `ForAI.exe --check-files`.
* The model server (Ollama) and the models are not part of it. `docs/MODELS.md` says what each
  kind of work asks of a model.
* It is a program that nobody signed, and no Setup program. Windows (SmartScreen) or a virus
  scanner may ask about it or refuse it.
* Coming from 0.1.0: unpack this one to a new folder and see "A later version" in
  `docs/WINDOWS_EXE.md`. The structure of a case's database is the one of 0.1.0.

**What has been tried, and what has not**

This archive was built on a hosted Windows Server machine from the commit of this release, and a
program used it there before it was published: the comparison of the files with their list, a
start, the refusal of a second copy, accounts, and the validation run by the program itself. The
tests of the same commit passed on Windows and Linux. In the three runs before it, one check
each failed on the hosted machines - two tests that depended on the machine and not on the
program, which were changed, and a network error of the browser on Windows, which did not come
again: `CHANGELOG.md`.

No person has started it with a double click on a screen. It has not been run on Windows 10 or
11, on a workstation, or beside a laboratory's virus scanner, and not with a model of the size
meant for casework. The workbench has **not** been validated for casework: everything a model
writes is a lead to check against the records, never a finding.
