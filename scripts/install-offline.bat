@echo off
rem Install ForAI Workbench from an offline bundle. No network access is used.
rem Requires Python (the version named in BUNDLE_TARGET.txt) to be installed already.
rem Before Python is installed, scripts\check-bundle.bat checks the bundle (docs\OFFLINE_INSTALL.md).
rem   install-offline.bat -ListSha256 VALUE    also compare the list with the value written down
rem                                            when the bundle was built
rem   install-offline.bat -Record FOLDER       where the record goes that is to be signed
rem Set FORAI_NO_PAUSE=1 to run unattended (the window then closes by itself).
rem With its full path: Windows looks for a bare name in the current folder first, and in this one
rem anybody could have put a powershell.exe.
set "WINDOWS_POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%WINDOWS_POWERSHELL%" (
    echo Windows PowerShell was not found at "%WINDOWS_POWERSHELL%"; nothing was installed.
    if not defined FORAI_NO_PAUSE pause
    exit /b 1
)
"%WINDOWS_POWERSHELL%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-offline.ps1" %*
set "CODE=%ERRORLEVEL%"
echo(
if "%CODE%"=="0" (echo Installation finished.) else (echo Installation FAILED ^(exit code %CODE%^). Nothing was started.)
if not defined FORAI_NO_PAUSE pause
exit /b %CODE%
