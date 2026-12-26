The workbench as one folder for a Windows workstation: unpack the archive and start `ForAI.exe`.
Nothing is installed, no Python has to be on the machine, and nothing is asked of a network.
`docs/WINDOWS_EXE.md` in the archive (and in the repository) has the steps; `CHANGELOG.md` says
what this version holds.

**Before you use it**

* Compare the SHA-256 of the archive with the `.sha256` file beside it, on the workstation:
  `powershell -Command "(Get-FileHash -Algorithm SHA256 ForAI-VERSION-windows-x64.zip).Hash"`.
  Then, in the unpacked folder, `ForAI.exe --check-files`.
* The model server (Ollama) and the models are not part of it. `docs/MODELS.md` says what each
  kind of work asks of a model.
* It is a program that nobody signed, and no Setup program. Windows (SmartScreen) or a virus
  scanner may ask about it or refuse it.

**What has been tried, and what has not**

This archive was built on a hosted Windows Server machine from the commit of this release, and a
program used it there before it was published: the comparison of the files with their list, a
start, the refusal of a second copy, accounts, and the validation run by the program itself. The
tests of the same commit passed on Windows and Linux.

No person has started it with a double click on a screen. It has not been run on Windows 10 or
11, on a workstation, or beside a laboratory's virus scanner, and not with a model of the size
meant for casework. The workbench has **not** been validated for casework: everything a model
writes is a lead to check against the records, never a finding.
