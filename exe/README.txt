ForAI Workbench
===============

This folder is the whole program. Nothing is installed, and nothing is asked of a network.

To start it: double-click ForAI.exe. A window opens that shows the address, and the page
opens in the default browser. That window is the workbench: closing it stops it.

Before the first start
  * Check the copy:   ForAI.exe --check-files
    and compare the SHA-256 of the archive with the one from the machine that built it.
  * To change a setting (where the data lies, the port, accounts), copy
    forai.example.toml to forai.toml in this folder and edit it. Without one, the data
    lies in the folder forai-data beside ForAI.exe, so this folder has to be one you may
    write to (not under "Program Files").

Other ways to start it, from a command prompt in this folder
  ForAI.exe --no-browser               start without opening a browser
  ForAI.exe --config D:\forai.toml     use another configuration
  ForAI.exe --first-account NAME       make the first account (accounts = true)
  ForAI.exe --reset-password NAME      set a new password for an account
  ForAI.exe --version

Windows may ask before it starts the program the first time: it is not signed.

docs\WINDOWS_EXE.md says what this folder holds, how it was built and what was and was not
tried with it. docs\USER_GUIDE.md is the guide to the workbench itself. The model server
(Ollama) is not part of this folder: docs\DEPLOYMENT.md.
