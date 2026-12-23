<#
.SYNOPSIS
    Install ForAI Workbench from an offline bundle. No network access is used.
.DESCRIPTION
    1. Checks every file in the bundle against SHA256SUMS.txt.
    2. Creates a Python virtual environment in .venv inside the bundle folder.
    3. Installs the bundled wheels with hash checking and with the package index disabled.
    4. Creates forai.toml from the example if there is none.
    Nothing is installed outside the bundle folder.
.PARAMETER Python
    Python launcher or interpreter to use. Default: "py -<version from BUNDLE_TARGET.txt>".
#>
param(
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $root
try {
    $version = "3.12"
    if (Test-Path "BUNDLE_TARGET.txt") {
        $line = Get-Content "BUNDLE_TARGET.txt" | Where-Object { $_ -like "python=*" } | Select-Object -First 1
        if ($line) { $version = $line.Substring(7).Trim() }
    }
    if ($Python -eq "") { $pythonCommand = @("py", "-$version") } else { $pythonCommand = @($Python) }
    $exe = $pythonCommand[0]
    $pre = @()
    if ($pythonCommand.Length -gt 1) { $pre = $pythonCommand[1..($pythonCommand.Length - 1)] }

    & $exe @pre --version
    if ($LASTEXITCODE -ne 0) {
        throw "Python $version was not found. Install it from the staged installer first, or pass -Python <path to python.exe>."
    }

    Write-Host "Checking bundle integrity..."
    & $exe @pre (Join-Path $root "scripts\verify_bundle.py") $root
    if ($LASTEXITCODE -ne 0) { throw "The bundle does not match SHA256SUMS.txt. Do not install it; copy it again." }

    if (-not (Test-Path ".venv\Scripts\python.exe")) {
        Write-Host "Creating virtual environment..."
        & $exe @pre -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment." }
    }

    Write-Host "Installing dependencies from the bundled wheels (no network)..."
    $env:PIP_NO_INDEX = "1"
    $env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
    & ".venv\Scripts\python.exe" -m pip install --no-index --find-links (Join-Path $root "wheels") `
        --require-hashes --only-binary=:all: -r (Join-Path $root "backend\requirements.lock.txt")
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }

    $env:PYTHONPATH = Join-Path $root "backend"
    & ".venv\Scripts\python.exe" -m forai --version
    if ($LASTEXITCODE -ne 0) { throw "The application did not start; see the message above." }

    if (-not (Test-Path "forai.toml") -and (Test-Path "forai.example.toml")) {
        Copy-Item "forai.example.toml" "forai.toml"
        Write-Host "Created forai.toml. Edit data_dir before creating cases."
    }
    Write-Host ""
    Write-Host "Installed. Start the workbench with scripts\start-forai.bat"
} finally {
    Pop-Location
}
