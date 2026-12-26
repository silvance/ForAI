<#
.SYNOPSIS
    Compare what this installation gives for known-answer data with the right answers.
.DESCRIPTION
    Runs scripts\validate.py with the Python of the installation. Your cases, your forai.toml
    and your data directory are not used. What a run shows and what it does not is in
    docs\VALIDATION.md. Exit code 0: every comparison agreed; 1: at least one did not;
    2: the comparison could not be made.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\validate-forai.ps1
    The record goes into a new folder under validation-records.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\validate-forai.ps1 -Record D:\Records\1 -Local D:\KnownFiles
#>
param(
    [string]$Record = "",
    [string]$Local = "",
    [string]$DataDir = "",
    [int]$Port = 0,
    [switch]$NameFiles,
    [switch]$NameMachine,
    [switch]$Keep,
    [switch]$Model,
    [string]$BaseUrl = "",
    [string]$Provider = "",
    [string]$ChatModel = "",
    [string]$EmbeddingModel = "",
    [int]$NumCtx = 0,
    [switch]$AllowLan,
    [string]$CaFile = ""
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    Write-Host "Python environment not found at $root\.venv. Run scripts\install-offline.bat first (see docs\OFFLINE_INSTALL.md)." -ForegroundColor Red
    exit 2
}
$env:PYTHONUTF8 = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"

$arguments = @((Join-Path $root "scripts\validate.py"))
if ($Record -ne "") { $arguments += @("--record", $Record) } else { $arguments += "--new-record" }
if ($Local -ne "") { $arguments += @("--local", $Local) }
if ($DataDir -ne "") { $arguments += @("--data-dir", $DataDir) }
if ($Port -ne 0) { $arguments += @("--port", "$Port") }
if ($NameFiles) { $arguments += "--name-files" }
if ($NameMachine) { $arguments += "--name-machine" }
if ($Keep) { $arguments += "--keep" }
if ($Model) { $arguments += "--model" }
if ($BaseUrl -ne "") { $arguments += @("--base-url", $BaseUrl) }
if ($Provider -ne "") { $arguments += @("--provider", $Provider) }
if ($ChatModel -ne "") { $arguments += @("--chat-model", $ChatModel) }
if ($EmbeddingModel -ne "") { $arguments += @("--embedding-model", $EmbeddingModel) }
if ($NumCtx -ne 0) { $arguments += @("--num-ctx", "$NumCtx") }
if ($AllowLan) { $arguments += "--allow-lan" }
if ($CaFile -ne "") { $arguments += @("--ca-file", $CaFile) }

& $python @arguments
exit $LASTEXITCODE
