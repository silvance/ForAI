<#
.SYNOPSIS
    Install ForAI Workbench from an offline bundle. No network access is used.
.DESCRIPTION
    1. Checks every file in the bundle against SHA256SUMS.txt with check-bundle.ps1, before anything
       else: until then nothing that stands in the bundle is used.
    2. Checks that the Python named in BUNDLE_TARGET.txt is installed (64-bit).
    3. Creates a Python virtual environment in .venv inside the bundle folder, or uses again
       the one it made there. A folder .venv that holds none is refused.
    4. Installs the bundled wheels with hash checking and with the package index disabled.
    5. Creates forai.toml from the example if there is none, and says so if there is one.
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

function Test-Same([string]$one, [string]$other) {
    # -eq and -ne pass over characters that cannot be seen (see check-bundle.ps1).
    return [string]::Equals($one, $other, [System.StringComparison]::Ordinal)
}

# A folder named with -Record is meant from where the installer was started.
if ($Record.Length -gt 0) { $Record = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Record) }

Push-Location -LiteralPath $root
try {
    Write-Host "Checking bundle integrity..."
    & (Join-Path $PSScriptRoot "check-bundle.ps1") -Bundle $root -ListSha256 $ListSha256
    if ($LASTEXITCODE -ne 0) { throw "The bundle was not found to be as it was built; see the lines above. Nothing was installed." }

    # What was there before this run, for what is said below and for the record.
    $venv = Join-Path $root ".venv"
    $venvPython = Join-Path $venv "Scripts\python.exe"
    $config = Join-Path $root "forai.toml"
    $hadVenv = [System.IO.Directory]::Exists($venv) -or [System.IO.File]::Exists($venv)
    $hadConfig = [System.IO.File]::Exists($config) -or [System.IO.Directory]::Exists($config)
    if ($hadVenv -and -not ([System.IO.File]::Exists($venvPython) -and [System.IO.File]::Exists((Join-Path $venv "pyvenv.cfg")))) {
        throw "The folder .venv holds no Python environment made by this installer, so that nothing was installed: delete the folder .venv and run this installer again."
    }

    # The text goes to the Python launcher: only what the builder writes is taken.
    $target = Join-Path $root "BUNDLE_TARGET.txt"
    $named = [regex]::Match([System.IO.File]::ReadAllText($target), '\Aplatform=(?:win_amd64|win_arm64)\r?\npython=(3\.[1-9][0-9])\r?\n\z')
    if (-not $named.Success) {
        throw "BUNDLE_TARGET.txt does not name 64-bit Windows and a version of Python as the builder writes them; nothing was installed."
    }
    $version = $named.Groups[1].Value

    if ($Python.Length -eq 0) {
        $launcher = @(Get-Command "py" -CommandType Application -ErrorAction SilentlyContinue)
        if ($launcher.Count -eq 0) {
            throw "The Python launcher (py.exe) was not found. Install Python $version (64-bit) from the staged installer, or pass -Python <full path to python.exe>."
        }
        $exe = $launcher[0].Source
        $pre = @("-$version")
    } else {
        if (-not (Test-Path -LiteralPath $Python)) { throw "Python was not found at $Python." }
        $exe = (Resolve-Path -LiteralPath $Python).ProviderPath
        $pre = @()
    }

    $found = Get-PythonInfo $exe $pre
    if ($found.Length -eq 0) {
        throw "Python $version was not found. Install it from the staged installer first, or pass -Python <full path to python.exe>."
    }
    if (-not (Test-Same $found "$version 64")) {
        throw "This bundle was built for 64-bit Python $version, but the interpreter found is Python $found-bit. The bundled packages will not install on it."
    }
    Write-Host "Using 64-bit Python $version."

    # -I: Python takes no module from the current folder, from the script's or from PYTHONPATH.
    if ($hadVenv) {
        $existing = Get-PythonInfo $venvPython @()
        if (-not (Test-Same $existing "$version 64")) {
            throw "The existing environment in .venv was made with a different Python ($existing). Delete the .venv folder and run this installer again."
        }
        Write-Host "Reusing the existing virtual environment."
    } else {
        Write-Host "Creating virtual environment..."
        & $exe @pre -I -m venv $venv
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

    if ($hadConfig) {
        Write-Host "forai.toml was there before this installation and is kept; read it before the first start, because it says where the cases are kept and what the workbench may contact."
    } else {
        Copy-Item -LiteralPath (Join-Path $root "forai.example.toml") -Destination $config
        Write-Host "Created forai.toml. Edit data_dir before creating cases."
    }

    Write-Host "Writing the installation record..."
    $options = @("--new-record")
    if ($Record.Length -gt 0) { $options = @("--record", $Record) }
    if ($NameMachine) { $options += "--name-machine" }
    if ($ListSha256.Length -gt 0) { $options += @("--list-sha256", $ListSha256) }
    if ($hadVenv) { $options += @("--environment", "there-before") } else { $options += @("--environment", "made") }
    if ($hadConfig) { $options += @("--configuration", "there-before") } else { $options += @("--configuration", "made") }
    & $venvPython -I (Join-Path $root "scripts\installation_record.py") @options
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
