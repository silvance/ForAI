@echo off
rem Start ForAI Workbench on this machine and open it in the default browser.
rem Double-click this file, or run it from a command prompt.
rem   start-forai.bat --no-browser     start without opening a browser window
rem   start-forai.bat --first-account SIGN-IN-NAME
rem                                    make the first account on this machine, then end
rem   start-forai.bat --reset-password SIGN-IN-NAME
rem                                    set a new password for an account, then end
rem Any other arguments are passed to the application (see: python -m forai --help).
setlocal
set "ROOT=%~dp0.."
pushd "%ROOT%"

if not exist ".venv\Scripts\python.exe" (
    echo The Python environment was not found at "%CD%\.venv".
    echo Run scripts\install-offline.bat first ^(see docs\OFFLINE_INSTALL.md^).
    popd
    if not defined FORAI_NO_PAUSE pause
    exit /b 1
)

rem Run from source in this folder; never contact a package index or a proxy, and do
rem not write compiled files into the hash-checked source folders.
set "PYTHONPATH=%CD%\backend"
set "PYTHONUTF8=1"
rem Take no module from the folder it is started in: only what the bundle lists is checked.
set "PYTHONSAFEPATH=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PIP_NO_INDEX=1"
set "OTEL_SDK_DISABLED=true"
set "NO_PROXY=127.0.0.1,localhost,::1"

set "CONFIG_ARGS="
if exist "forai.toml" set CONFIG_ARGS=--config "forai.toml"

set "BROWSER_ARG=--open-browser"
set "REST="
set "COMMAND="
:next_argument
if "%~1"=="" goto run
if /i "%~1"=="--first-account" set "COMMAND=1"
if /i "%~1"=="--reset-password" set "COMMAND=1"
if /i "%~1"=="--no-browser" (set "BROWSER_ARG=") else (set REST=%REST% %1)
shift
goto next_argument

:run
rem A command asks its questions and ends: nothing is started and no browser opened.
if defined COMMAND (set "BROWSER_ARG=") else (echo Starting ForAI Workbench. Close this window to stop it.)
".venv\Scripts\python.exe" -m forai %CONFIG_ARGS% %BROWSER_ARG% %REST%
set "CODE=%ERRORLEVEL%"
popd
if defined COMMAND exit /b %CODE%
if not "%CODE%"=="0" if not defined FORAI_NO_PAUSE pause
exit /b %CODE%
