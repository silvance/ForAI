@echo off
rem Install ForAI Workbench from an offline bundle. No network access is used.
rem Requires Python (the version named in BUNDLE_TARGET.txt) to be installed already.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-offline.ps1" %*
if errorlevel 1 pause
