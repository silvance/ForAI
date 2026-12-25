<#
.SYNOPSIS
    Start ForAI Workbench on this machine and open it in the default browser.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\start-forai.ps1
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\start-forai.ps1 -NoBrowser -Config D:\forai.toml
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\start-forai.ps1 -FirstAccount SIGN-IN-NAME
    Makes the first account on this machine and ends. -ResetPassword SIGN-IN-NAME sets a new password.
#>
param(
    [string]$Config = "",
    [switch]$NoBrowser,
    [string]$FirstAccount = "",
    [string]$ResetPassword = ""
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    # Write-Host, not Write-Error: with ErrorActionPreference = Stop the latter would end
    # the script before the exit code below is set.
    Write-Host "Python environment not found at $root\.venv. Run scripts\install-offline.bat first (see docs\OFFLINE_INSTALL.md)." -ForegroundColor Red
    exit 1
}

# Run from source in this folder; never contact a package index or a proxy, and do not
# write compiled files into the (hash-checked) source folders.
$env:PYTHONPATH = Join-Path $root "backend"
$env:PYTHONUTF8 = "1"
# Take no module from the folder it is started in: only what the bundle lists is checked.
$env:PYTHONSAFEPATH = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PIP_NO_INDEX = "1"
$env:OTEL_SDK_DISABLED = "true"
$env:NO_PROXY = "127.0.0.1,localhost,::1"

$arguments = @("-m", "forai")
$default = Join-Path $root "forai.toml"
if ($Config -eq "" -and (Test-Path -LiteralPath $default)) { $Config = $default }
if ($Config -ne "") { $arguments += @("--config", $Config) }
$command = $true
if ($FirstAccount -ne "") { $arguments += @("--first-account", $FirstAccount) }
elseif ($ResetPassword -ne "") { $arguments += @("--reset-password", $ResetPassword) }
else {
    $command = $false
    if (-not $NoBrowser) { $arguments += "--open-browser" }
}

Push-Location -LiteralPath $root
try {
    if (-not $command) { Write-Host "Starting ForAI Workbench. Press Ctrl+C to stop it." }
    & $python @arguments
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
