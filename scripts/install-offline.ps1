<#
.SYNOPSIS
    Install ForAI Workbench from an offline bundle. No network access is used.
.DESCRIPTION
    1. Checks that the Python named in BUNDLE_TARGET.txt is installed (64-bit).
    2. Checks every file in the bundle against SHA256SUMS.txt.
       (check-bundle.bat does that before Python is there; here it is done again.)
    3. Creates a Python virtual environment in .venv inside the bundle folder.
    4. Installs the bundled wheels with hash checking and with the package index disabled.
    5. Creates forai.toml from the example if there is none.
    6. Writes a record of what it compared, to be completed and signed.
    Nothing is installed outside the bundle folder.
.PARAMETER ListSha256
    The SHA-256 of SHA256SUMS.txt written down when the bundle was built; another one is refused.
.PARAMETER Record
    Folder for the record. Default: a new one under installation-records, in the bundle folder.
.PARAMETER NameMachine
    Put this machine's name into the record. It is left out otherwise.
.PARAMETER Python
    Full path to python.exe. Default: the Python launcher, "py -<version from BUNDLE_TARGET.txt>".
#>
param(
    [string]$Python = "",
    [string]$ListSha256 = "",
    [string]$Record = "",
    [switch]$NameMachine
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$probe = "import struct, sys; print('%d.%d %d' % (sys.version_info[0], sys.version_info[1], struct.calcsize('P') * 8))"

function Get-PythonInfo($exe, $pre) {
    # "<major>.<minor> <bits>" of an interpreter, or "" if it cannot be run. All of its
    # output is collected before the first line is taken: with the pipeline cut short by
    # Select-Object -First 1 the exit code could not be relied on, and a working Python
    # was reported as missing (first run on Windows Server 2025, Windows PowerShell 5.1).
    $info = ""
    try {
        $lines = @(& $exe @pre -I -c $probe 2>$null)
        if ($LASTEXITCODE -eq 0 -and $lines.Count -gt 0) { $info = "$($lines[0])".Trim() }
    } catch { $info = "" }
    return $info
}

# A folder named with -Record is meant from where the installer was started.
if ($Record -ne "") { $Record = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Record) }

Push-Location -LiteralPath $root
try {
    $version = "3.12"
    $target = Join-Path $root "BUNDLE_TARGET.txt"
    if (Test-Path -LiteralPath $target) {
        $line = Get-Content -LiteralPath $target | Where-Object { $_ -like "python=*" } | Select-Object -First 1
        if ($line) { $version = $line.Substring(7).Trim() }
    }

    if ($Python -eq "") {
        if (-not (Get-Command "py" -ErrorAction SilentlyContinue)) {
            throw "The Python launcher (py.exe) was not found. Install Python $version (64-bit) from the staged installer, or pass -Python <full path to python.exe>."
        }
        $exe = "py"
        $pre = @("-$version")
    } else {
        if (-not (Test-Path -LiteralPath $Python)) { throw "Python was not found at $Python." }
        $exe = $Python
        $pre = @()
    }

    $found = Get-PythonInfo $exe $pre
    if (-not $found) {
        throw "Python $version was not found. Install it from the staged installer first, or pass -Python <full path to python.exe>."
    }
    if ($found -ne "$version 64") {
        throw "This bundle was built for 64-bit Python $version, but the interpreter found is Python $found-bit. The bundled packages will not install on it."
    }
    Write-Host "Using 64-bit Python $version."

    Write-Host "Checking bundle integrity..."
    # -I: Python takes no module from the current folder, from the script's or from PYTHONPATH.
    $given = @()
    if ($ListSha256 -ne "") { $given = @("--list-sha256", $ListSha256) }
    & $exe @pre -I (Join-Path $root "scripts\verify_bundle.py") $root @given
    if ($LASTEXITCODE -ne 0) { throw "The bundle was not found to be as it was built; see the lines above. Nothing was installed." }

    $venvPython = Join-Path $root ".venv\Scripts\python.exe"
    $reused = @()
    if (Test-Path -LiteralPath $venvPython) {
        $reused = @("--reused")
        $existing = Get-PythonInfo $venvPython @()
        if ($existing -ne "$version 64") {
            throw "The existing environment in .venv was made with a different Python ($existing). Delete the .venv folder and run this installer again."
        }
        Write-Host "Reusing the existing virtual environment."
    } else {
        Write-Host "Creating virtual environment..."
        & $exe @pre -I -m venv (Join-Path $root ".venv")
        if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment." }
    }

    Write-Host "Installing dependencies from the bundled wheels (no network)..."
    $env:PIP_NO_INDEX = "1"
    $env:PIP_NO_CACHE_DIR = "1"
    $env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
    $env:PIP_CONFIG_FILE = "nul"
    & $venvPython -I -m pip install --no-index --find-links (Join-Path $root "wheels") `
        --require-hashes --only-binary=:all: -r (Join-Path $root "backend\requirements.lock.txt")
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }

    $env:PYTHONPATH = Join-Path $root "backend"
    $env:PYTHONSAFEPATH = "1"
    $env:PYTHONDONTWRITEBYTECODE = "1"
    & $venvPython -m forai --version
    if ($LASTEXITCODE -ne 0) { throw "The application did not start; see the message above." }

    $config = Join-Path $root "forai.toml"
    $example = Join-Path $root "forai.example.toml"
    if (-not (Test-Path -LiteralPath $config) -and (Test-Path -LiteralPath $example)) {
        Copy-Item -LiteralPath $example -Destination $config
        Write-Host "Created forai.toml. Edit data_dir before creating cases."
    }

    Write-Host "Writing the installation record..."
    $where = @("--new-record")
    if ($Record -ne "") { $where = @("--record", $Record) }
    if ($NameMachine) { $where += "--name-machine" }
    & $venvPython -I (Join-Path $root "scripts\installation_record.py") @where @given @reused
    if ($LASTEXITCODE -eq 1) { throw "What was installed is not what the bundle holds; see the lines above and the record." }
    if ($LASTEXITCODE -ne 0) { throw "The packages are installed, but no record could be written; see the line above." }
    Write-Host ""
    Write-Host "Installed. Start the workbench with scripts\start-forai.bat"
    exit 0
} catch {
    Write-Host ""
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
} finally {
    Pop-Location
}
