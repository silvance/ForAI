@echo off
rem Start ForAI Workbench on this machine and open it in the default browser.
rem Double-click this file, or run it from a command prompt.
setlocal
set "ROOT=%~dp0.."
pushd "%ROOT%"

if not exist ".venv\Scripts\python.exe" (
    echo The Python environment was not found at "%CD%\.venv".
    echo Run scripts\install-offline.bat first ^(see docs\OFFLINE_INSTALL.md^).
    popd
    pause
    exit /b 1
)

rem Run from source in this folder; never contact a package index or a proxy.
set "PYTHONPATH=%CD%\backend"
set "PYTHONUTF8=1"
set "PIP_NO_INDEX=1"
set "OTEL_SDK_DISABLED=true"
set "NO_PROXY=127.0.0.1,localhost,::1"

set "CONFIG_ARGS="
if exist "forai.toml" set CONFIG_ARGS=--config "forai.toml"

echo Starting ForAI Workbench. Close this window to stop it.
".venv\Scripts\python.exe" -m forai %CONFIG_ARGS% --open-browser %*
set "CODE=%ERRORLEVEL%"
popd
if not "%CODE%"=="0" pause
exit /b %CODE%
