<#
.SYNOPSIS
    Start ForAI Workbench on this machine and open it in the default browser.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\start-forai.ps1
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\start-forai.ps1 -NoBrowser -Config D:\forai.toml
#>
param(
    [string]$Config = "",
    [switch]$NoBrowser
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Error "Python environment not found at $root\.venv. Run scripts\install-offline.ps1 first (see docs\OFFLINE_INSTALL.md)."
    exit 1
}

# Run from source in this folder; never contact a package index or a proxy.
$env:PYTHONPATH = Join-Path $root "backend"
$env:PYTHONUTF8 = "1"
$env:PIP_NO_INDEX = "1"
$env:OTEL_SDK_DISABLED = "true"
$env:NO_PROXY = "127.0.0.1,localhost,::1"

$arguments = @("-m", "forai")
if ($Config -eq "" -and (Test-Path (Join-Path $root "forai.toml"))) { $Config = Join-Path $root "forai.toml" }
if ($Config -ne "") { $arguments += @("--config", $Config) }
if (-not $NoBrowser) { $arguments += "--open-browser" }

Push-Location $root
try {
    Write-Host "Starting ForAI Workbench. Press Ctrl+C to stop it."
    & $python @arguments
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
