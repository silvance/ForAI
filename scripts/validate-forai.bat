@echo off
rem Compare what this installation gives for known-answer data with the right answers.
rem Double-click this file, or run it from a command prompt:
rem   validate-forai.bat                       the record goes into a new folder validation-records
rem   validate-forai.bat --record D:\Records\1  or into the folder you name
rem   validate-forai.bat --local D:\KnownFiles --record D:\Records\2    also your own files
rem Every option: validate-forai.bat --help. What a run shows and what not: docs\VALIDATION.md.
rem Your cases, your forai.toml and your data directory are not used.
rem Set FORAI_NO_PAUSE=1 to run unattended (the window then closes by itself).
setlocal
set "ROOT=%~dp0.."
pushd "%ROOT%"

if not exist ".venv\Scripts\python.exe" (
    echo The Python environment was not found at "%CD%\.venv".
    echo Run scripts\install-offline.bat first ^(see docs\OFFLINE_INSTALL.md^).
    popd
    if not defined FORAI_NO_PAUSE pause
    exit /b 2
)

set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHON=%CD%\.venv\Scripts\python.exe"
set "SCRIPT=%CD%\scripts\validate.py"
rem Back to the folder it was started from: a folder named with --record is meant from there.
popd
set "NEW_RECORD="
if "%~1"=="" set "NEW_RECORD=--new-record"
"%PYTHON%" "%SCRIPT%" %NEW_RECORD% %*
set "CODE=%ERRORLEVEL%"
if not defined FORAI_NO_PAUSE pause
exit /b %CODE%
