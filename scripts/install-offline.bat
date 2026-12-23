@echo off
rem Install ForAI Workbench from an offline bundle. No network access is used.
rem Requires Python (the version named in BUNDLE_TARGET.txt) to be installed already.
rem Set FORAI_NO_PAUSE=1 to run unattended (the window then closes by itself).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-offline.ps1" %*
set "CODE=%ERRORLEVEL%"
echo.
if "%CODE%"=="0" (echo Installation finished.) else (echo Installation FAILED ^(exit code %CODE%^). Nothing was started.)
if not defined FORAI_NO_PAUSE pause
exit /b %CODE%
