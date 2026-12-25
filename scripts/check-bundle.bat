@echo off
rem Check this offline bundle against its list SHA256SUMS.txt, before anything is installed.
rem Double-click this file, or run it from a command prompt:
rem   check-bundle.bat                       then compare the SHA-256 it shows with the one written down
rem   check-bundle.bat -ListSha256 VALUE     or give the one written down when the bundle was built
rem Needs nothing but Windows itself: no Python and no network. Nothing is written or changed.
rem Exit code 0: no problem; 1: at least one; 2: the check could not be made.
rem Set FORAI_NO_PAUSE=1 to run unattended (the window then closes by itself).
rem With its full path: Windows looks for a bare name in the current folder first, and in this one
rem anybody could have put a powershell.exe.
set "WINDOWS_POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%WINDOWS_POWERSHELL%" (
    echo Windows PowerShell was not found at "%WINDOWS_POWERSHELL%"; nothing was checked.
    if not defined FORAI_NO_PAUSE pause
    exit /b 2
)
"%WINDOWS_POWERSHELL%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0check-bundle.ps1" %*
set "CODE=%ERRORLEVEL%"
if not defined FORAI_NO_PAUSE pause
exit /b %CODE%
