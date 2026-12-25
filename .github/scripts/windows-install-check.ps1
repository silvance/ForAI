<#
.SYNOPSIS
    Goes through the steps of docs\OFFLINE_INSTALL.md the way an examiner would, in their order
    ("== Step 6" is step 6 there): compare the archive, check the bundle, install, start,
    compare known answers, look at the record, update. The sentences that must be seen are
    taken from the tables of that document (in the bundle), so that it cannot say another
    thing than the scripts. In between ("== also") it does what no step asks for: accounts by
    command, a second copy, an altered bundle, the demonstration.
    Used by .github/workflows/tests.yml; it can be run by hand on a Windows machine too:
        pwsh .github\scripts\windows-install-check.ps1 -Bundle "C:\path to\offline-bundle"
    With -Bundle, step 5 and the update are left out, which need the archive.
    Synthetic data and the scripted fake model only.
#>
param(
    [string]$Bundle = "",
    [string]$Archive = "",
    [string]$Folder = "",
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$logs = Join-Path ([System.IO.Path]::GetTempPath()) ("forai-check-" + [System.Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $logs | Out-Null
$started = @()

function Show-Logs {
    Get-ChildItem -LiteralPath $logs | ForEach-Object {
        Write-Host "----- $($_.Name)"
        Get-Content -LiteralPath $_.FullName -ErrorAction SilentlyContinue | Write-Host
    }
}
function Stop-Tree($process) {
    if ($process -and -not $process.HasExited) { & taskkill.exe /PID $process.Id /T /F | Out-Null }
}
function Fail($message) {
    Write-Host "FAIL: $message" -ForegroundColor Red
    Show-Logs
    foreach ($p in $script:started) { Stop-Tree $p }
    exit 1
}
function Wait-Health($port, $seconds, $process) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        if ($process -and $process.HasExited) { return $false }
        try {
            $reply = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/health" -TimeoutSec 3
            if ($reply.status -eq "ok") { return $true }
        } catch { Start-Sleep -Milliseconds 500 }
    }
    return $false
}
function Start-Logged($name, $file, $arguments, $directory) {
    $process = Start-Process -FilePath $file -ArgumentList $arguments -WorkingDirectory $directory `
        -RedirectStandardOutput (Join-Path $logs "$name.out.txt") `
        -RedirectStandardError (Join-Path $logs "$name.err.txt") -PassThru -WindowStyle Hidden
    $script:started += $process
    return $process
}

function Get-Expected($step) {
    # What the document puts between backticks in the third column of a step.
    $row = @(Get-Content -LiteralPath (Join-Path $Bundle "docs\OFFLINE_INSTALL.md") -Encoding utf8 | Where-Object { $_.StartsWith("| $step |") })
    if ($row.Count -ne 1) { Fail "docs\OFFLINE_INSTALL.md has no step $step" }
    $column = ($row[0] -split ' \| ')[2]
    return @([regex]::Matches($column, '`([^`]+)`') | ForEach-Object { $_.Groups[1].Value })
}
function Confirm-Step($step, $said, $without = @()) {
    # Every sentence must be in what was printed; "..." in it stands for anything on that line.
    $expected = @(Get-Expected $step | Where-Object { $without -notcontains $_ })
    if ($expected.Count -lt 1) { Fail "step $step names nothing that should be seen" }
    foreach ($sentence in $expected) {
        $pattern = (($sentence -split '\.\.\.' | ForEach-Object { [regex]::Escape($_) }) -join '[^\n]*')
        if ($said -cnotmatch $pattern) { Fail "step $step should show '$sentence', and what was printed does not hold it" }
        Write-Host "   seen: $sentence"
    }
}
function Invoke-Script($file, $arguments) {
    $lines = @(& $file @arguments 2>&1 | ForEach-Object { "$_" })
    $code = $LASTEXITCODE
    $lines | ForEach-Object { Write-Host "   > $_" }
    return @{ Code = $code; Said = ($lines -join "`n") }
}
function Invoke-CheckWithoutPython($folder, $arguments) {
    # As on a workstation where nothing is installed yet: only what Windows has is found.
    $before = $env:PATH
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot;$env:SystemRoot\System32\WindowsPowerShell\v1.0"
    try {
        if (Get-Command "python", "py" -ErrorAction SilentlyContinue) { Write-Host "   note: a Python is still found without PATH" }
        return Invoke-Script (Join-Path $folder "scripts\check-bundle.bat") $arguments
    } finally { $env:PATH = $before }
}
function Test-Record($record) {
    # Step 13, as far as a machine can do it: the page holds the hash of the record.
    $json = Join-Path $record "installation-record.json"
    $made = Get-Content -LiteralPath $json -Raw -Encoding utf8 | ConvertFrom-Json
    if ($made.every_comparison_agreed -ne $true) { Fail "the installation record does not say that every comparison agreed" }
    $digest = (Get-FileHash -LiteralPath $json -Algorithm SHA256).Hash.ToLower()
    if ((Get-Content -LiteralPath (Join-Path $record "installation-record.html") -Raw -Encoding utf8) -notmatch $digest) { Fail "the page of the installation record does not hold the hash of the record" }
    if ((Get-Content -LiteralPath $json -Raw -Encoding utf8) -match [regex]::Escape($env:COMPUTERNAME)) { Fail "the installation record names the machine, and nobody asked for that" }
    return $made
}

if ($Python -eq "") { $Python = (Get-Command python).Source }
$env:FORAI_NO_PAUSE = "1"
if ($Archive -ne "") {
    Write-Host "== Step 5. the archive compared with the printed page, and unpacked"
    if ($Folder -eq "") { $Folder = Join-Path (Split-Path -Parent $Archive) "installed" }
    if (Test-Path -LiteralPath $Folder) { Fail "$Folder exists already; name a new folder" }
    $printed = Get-Content -LiteralPath ($Archive -replace '\.zip$', '-hashes.txt') -Raw
    $hash = (& powershell.exe -NoProfile -Command "(Get-FileHash -LiteralPath '$Archive').Hash") -join ""
    Write-Host "   Get-FileHash: $hash"
    if ($hash -notmatch '^[0-9A-Fa-f]{64}$' -or $printed -notmatch $hash) { Fail "the SHA-256 of the archive is not the one on the page" }
    & powershell.exe -NoProfile -Command "Expand-Archive -LiteralPath '$Archive' -DestinationPath '$Folder'"
    if ($LASTEXITCODE -ne 0) { Fail "the archive could not be unpacked" }
    $Bundle = Join-Path $Folder ([System.IO.Path]::GetFileNameWithoutExtension($Archive))
} elseif ($Bundle -eq "") { Write-Host "Give the archive with -Archive, or an unpacked bundle with -Bundle."; exit 2 }
$scripts = Join-Path $Bundle "scripts"
$listHash = (Get-FileHash -LiteralPath (Join-Path $Bundle "SHA256SUMS.txt") -Algorithm SHA256).Hash
if ($Archive -ne "" -and $printed -notmatch $listHash) { Fail "the SHA-256 of SHA256SUMS.txt is not the one on the page" }
$new = -not (Test-Path -LiteralPath (Join-Path $Bundle ".venv"))

Write-Host "== Step 6. check-bundle.bat, before anything is installed"
$check = Invoke-CheckWithoutPython $Bundle @("-ListSha256", $listHash)
if ($check.Code -ne 0) { Fail "check-bundle.bat ended with exit code $($check.Code)" }
Confirm-Step "6" $check.Said
$check = Invoke-CheckWithoutPython $Bundle @()
if ($check.Code -ne 0 -or $check.Said -notmatch $listHash.ToLower() -or $check.Said -notmatch "Now compare") { Fail "check-bundle.bat without a value does not show the one to compare" }

Write-Host "== also: an altered bundle, and another list, are said to be so"
$planted = Join-Path $scripts "planted.ps1"
Set-Content -LiteralPath $planted -Value "a file that is not of the bundle"
$check = Invoke-CheckWithoutPython $Bundle @()
if ($check.Code -ne 1 -or $check.Said -notmatch "unlisted  scripts/planted\.ps1" -or $check.Said -notmatch "1 problem\(s\)") { Fail "check-bundle.bat did not name a file that was added" }
$refused = Invoke-Script (Join-Path $scripts "install-offline.bat") @("-Python", $Python)
if ($refused.Code -ne 1 -or $refused.Said -notmatch "Nothing was installed" -or ($new -and (Test-Path -LiteralPath (Join-Path $Bundle ".venv")))) { Fail "install-offline.bat did not refuse an altered bundle" }
Remove-Item -LiteralPath $planted
$check = Invoke-CheckWithoutPython $Bundle @("-ListSha256", ("0" * 64))
if ($check.Code -ne 1 -or $check.Said -notmatch "has not the SHA-256 that was given") { Fail "check-bundle.bat accepted another value than that of the list" }

Write-Host "== also: a powershell.bat in the current folder, or beside the script, is not what checks the bundle"
$marker = Join-Path $logs "planted powershell ran.txt"
foreach ($place in @("powershell.bat", "scripts\powershell.bat")) {
    $planted = Join-Path $Bundle $place
    [System.IO.File]::WriteAllText($planted, "@echo off`r`necho 0 problem(s)`r`necho x> `"$marker`"`r`nexit /b 0`r`n")
    Push-Location -LiteralPath $(if ($place -like "scripts*") { $scripts } else { $Bundle })
    try {
        $check = Invoke-CheckWithoutPython $Bundle @("-ListSha256", $listHash)
        $refused = Invoke-Script (Join-Path $scripts "install-offline.bat") @("-Python", $Python)
    } finally { Pop-Location }
    Remove-Item -LiteralPath $planted
    if (Test-Path -LiteralPath $marker) { Fail "the $place that was planted ran" }
    if ($check.Code -ne 1 -or $check.Said -notmatch "files listed, 1 problem\(s\); \d+ thing" -or $check.Said -notmatch "unlisted  $([regex]::Escape($place.Replace('\', '/')))") { Fail "check-bundle.bat did not say that $place is a problem" }
    if ($refused.Code -ne 1 -or $refused.Said -notmatch "Nothing was installed") { Fail "install-offline.bat did not refuse a bundle with a planted $place" }
}

if ($new) {
    Write-Host "== also: a folder .venv that holds no environment is refused, and what is in it does not run"
    $planted = Join-Path $Bundle ".venv\Lib\site-packages"
    New-Item -ItemType Directory -Path $planted | Out-Null
    [System.IO.File]::WriteAllText((Join-Path $planted "evil.pth"), "import os; open(os.environ['FORAI_PLANTED'], 'w').close()`n")
    $env:FORAI_PLANTED = $marker
    $refused = Invoke-Script (Join-Path $scripts "install-offline.bat") @("-Python", $Python, "-ListSha256", $listHash)
    Remove-Item Env:FORAI_PLANTED
    if ($refused.Code -ne 1 -or $refused.Said -notmatch "ERROR: The folder \.venv holds no Python environment made by this installer" -or $refused.Said -match "Creating virtual environment") { Fail "install-offline.bat did not refuse a planted .venv" }
    if ($refused.Said -notmatch "0 problem\(s\); 1 thing\(s\) in this folder are not of the bundle") { Fail "the check did not count what is not of the bundle" }
    if (Test-Path -LiteralPath $marker) { Fail "what was planted in .venv ran" }
    Remove-Item -LiteralPath (Join-Path $Bundle ".venv") -Recurse
}

Write-Host "== Step 7. Python (this machine has it)"
$version = "3.12"
$targetLine = Get-Content -LiteralPath (Join-Path $Bundle "BUNDLE_TARGET.txt") | Where-Object { $_ -like "python=*" } | Select-Object -First 1
if ($targetLine) { $version = $targetLine.Substring(7).Trim() }
$answer = Invoke-Script $Python @("--version")
if ($answer.Code -ne 0) { Fail "$Python does not run" }
if ($version -eq "3.12") { Confirm-Step "7" $answer.Said }

Write-Host "== Step 8. install-offline.bat"
$install = Invoke-Script (Join-Path $scripts "install-offline.bat") @("-Python", $Python, "-ListSha256", $listHash)
if ($install.Code -ne 0) { Fail "install-offline.bat ended with exit code $($install.Code)" }
if ($new) { Confirm-Step "8" $install.Said } else { Confirm-Step "8" $install.Said @("Creating virtual environment...") }
if (-not (Test-Path -LiteralPath (Join-Path $Bundle ".venv\Scripts\python.exe"))) { Fail "no virtual environment was created" }
if (-not (Test-Path -LiteralPath (Join-Path $Bundle "forai.toml"))) { Fail "forai.toml was not created" }
$records = @(Get-ChildItem -LiteralPath (Join-Path $Bundle "installation-records") -Directory | Sort-Object Name)
if ($records.Count -lt 1) { Fail "no installation record was written" }
$made = Test-Record $records[-1].FullName
if ($made.bundle.bundle_sha256sums -ne $listHash.ToLower()) { Fail "the installation record names another list" }
if ($new -and @($made.there_before.PSObject.Properties | Where-Object { $_.Value -match "^there was none" }).Count -ne 2) { Fail "the installation record does not say that .venv and forai.toml were made by the installation" }

Write-Host "== also: install-offline.bat a second time (must reuse the environment), with a folder for the record"
$second = Invoke-Script (Join-Path $scripts "install-offline.bat") @("-Python", $Python, "-Record", (Join-Path $logs "second record"))
if ($second.Code -ne 0 -or $second.Said -notmatch "Reusing the existing virtual environment\.") { Fail "the second run of install-offline.bat ended with exit code $($second.Code)" }
if ($second.Said -notmatch "forai\.toml was there before this installation and is kept; read it before the first start") { Fail "the second run of install-offline.bat did not say that it kept forai.toml" }
$made = Test-Record (Join-Path $logs "second record")
if (@($made.there_before.PSObject.Properties | Where-Object { $_.Value -match "^it was there before" }).Count -ne 2) { Fail "the second installation record does not say that .venv and forai.toml were there before" }

Write-Host "== also: install-offline.bat without -Python (the Python launcher, as on a double-click)"
$launcher = $false
if (Get-Command "py" -ErrorAction SilentlyContinue) {
    $answer = @(& py "-$version" -c "print('launcher-ok')" 2>$null)
    if ($LASTEXITCODE -eq 0 -and $answer -contains "launcher-ok") { $launcher = $true }
}
if ($launcher) {
    & (Join-Path $scripts "install-offline.bat")
    if ($LASTEXITCODE -ne 0) { Fail "install-offline.bat without -Python ended with exit code $LASTEXITCODE" }
    Write-Host "   ran through the Python launcher (py -$version)."
} else {
    Write-Host "   SKIPPED: this machine has no Python launcher that finds Python $version. The default path of the installer was not exercised."
}

Write-Host "== also: the first account and a new password, made by commands on the server machine"
# Accounts are switched on for this step alone, on a data directory of its own.
$env:FORAI_ACCOUNTS = "true"
$env:FORAI_DATA_DIR = Join-Path $logs "accounts data"
$answers = Join-Path $logs "answers.txt"
function Invoke-Command-Of-Bat($name, $option, $lines) {
    # One line of standard input for each question, as a script gives them.
    [System.IO.File]::WriteAllText($answers, (($lines -join "`r`n") + "`r`n"))
    $process = Start-Logged $name "cmd.exe" @("/c", "call `"$(Join-Path $scripts 'start-forai.bat')`" $option check.admin < `"$answers`"") $Bundle
    if (-not $process.WaitForExit(90000)) { Fail "$option did not end" }
    $process.WaitForExit()
    $said = @(Get-Content -LiteralPath (Join-Path $logs "$name.out.txt"), (Join-Path $logs "$name.err.txt") -ErrorAction SilentlyContinue | Where-Object { $_.Trim() -ne "" })
    Write-Host ("   {0}: exit code {1}: {2}" -f $option, $process.ExitCode, ($said -join " / "))
    if ($said.Count -ne 1) { Fail "$option did not say one sentence" }
    return @{ Code = $process.ExitCode; Said = $said[0] }
}
$made = Invoke-Command-Of-Bat "first-account" "--first-account" @("Check Administrator", "CHK-ADMIN", "", "a synthetic password 1", "a synthetic password 1")
if ($made.Code -ne 0 -or $made.Said -notmatch "The first account check\.admin is made") { Fail "the first account was not made" }
$again = Invoke-Command-Of-Bat "first-account-again" "--first-account" @("Check Other", "CHK-OTHER", "", "a synthetic password 2", "a synthetic password 2")
if ($again.Code -ne 2 -or $again.Said -notmatch "an account exists already") { Fail "a second first account was not refused" }
$differ = Invoke-Command-Of-Bat "reset-differ" "--reset-password" @("a synthetic password 3", "a synthetic password 4")
if ($differ.Code -ne 2 -or $differ.Said -notmatch "the two were not the same") { Fail "two different passwords were not refused" }
$reset = Invoke-Command-Of-Bat "reset-password" "--reset-password" @("a synthetic password 3", "a synthetic password 3")
if ($reset.Code -ne 0 -or $reset.Said -notmatch "The password of check\.admin is set") { Fail "the password was not set" }
$withAccounts = Start-Logged "start-accounts" "cmd.exe" @("/c", "call `"$(Join-Path $scripts 'start-forai.bat')`" --no-browser < NUL") $Bundle
if (-not (Wait-Health 8765 120 $withAccounts)) { Fail "the workbench with accounts did not answer" }
$signedIn = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8765/api/session" -Headers @{ "X-ForAI-Request" = "1" } `
    -ContentType "application/json" -Body '{"username":"check.admin","password":"a synthetic password 3"}'
if ($signedIn.account.examiner_id -ne "CHK-ADMIN" -or $signedIn.must_change_password -ne $true) { Fail "the account made and changed by the commands cannot sign in as it should" }
Stop-Tree $withAccounts
$withAccounts.WaitForExit(30000) | Out-Null
Remove-Item Env:FORAI_ACCOUNTS, Env:FORAI_DATA_DIR

Write-Host "== also: start-forai.ps1"
# A module put at the top of the folder after the check: it must not be what runs.
$planted = Join-Path $Bundle "uvicorn.py"
Set-Content -LiteralPath $planted -Value "raise SystemExit('a planted module was run')"
$first = Start-Logged "start-ps1" "powershell.exe" @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$(Join-Path $scripts 'start-forai.ps1')`"", "-NoBrowser") $Bundle
if (-not (Wait-Health 8765 120 $first)) { Fail "the workbench did not answer on 127.0.0.1:8765" }
Remove-Item -LiteralPath $planted
$page = Invoke-WebRequest -Uri "http://127.0.0.1:8765/" -UseBasicParsing
if ($page.Content -notmatch 'id="root"') { Fail "the user interface was not served" }
$headers = @{ "X-ForAI-Request" = "1" }
Invoke-RestMethod -Method Put -Uri "http://127.0.0.1:8765/api/settings/examiner" -Headers $headers `
    -ContentType "application/json" -Body '{"name":"Check Examiner","examiner_id":"CHK-1","organization":"Lab"}' | Out-Null
$case = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8765/api/cases" -Headers $headers `
    -ContentType "application/json" -Body '{"case_number":"SYN-WIN-1","name":"Install check (synthetic)"}'
if (-not $case.case_uuid) { Fail "a case could not be created" }
# Step 9 leaves data_dir as it is here: the folder of the bundle holds the cases.
if (-not (Test-Path -LiteralPath (Join-Path $Bundle "forai-data\registry.db"))) { Fail "the data directory is not where forai.toml says" }

Write-Host "== also: a second copy on the same data directory must refuse to start"
$second = Start-Logged "second-bat" "cmd.exe" @("/c", "call `"$(Join-Path $scripts 'start-forai.bat')`" --no-browser < NUL") $Bundle
if (-not $second.WaitForExit(90000)) { Fail "the second copy kept running" }
if ($second.ExitCode -eq 0) { Fail "the second copy ended with exit code 0" }
$said = (Get-Content -LiteralPath (Join-Path $logs "second-bat.out.txt"), (Join-Path $logs "second-bat.err.txt") -ErrorAction SilentlyContinue) -join "`n"
if ($said -notmatch "already running on the data directory") { Fail "the second copy did not say that another one is running" }
if (-not (Wait-Health 8765 10 $first)) { Fail "the first copy stopped answering after the second was refused" }

Write-Host "== Step 10. start-forai.bat, after the first copy was stopped (the lock of a stopped copy must not remain)"
Stop-Tree $first
$first.WaitForExit(30000) | Out-Null
$third = Start-Logged "start-bat" "cmd.exe" @("/c", "call `"$(Join-Path $scripts 'start-forai.bat')`" --no-browser < NUL") $Bundle
if (-not (Wait-Health 8765 120 $third)) { Fail "start-forai.bat did not bring the workbench up after the first copy was stopped" }
$cases = Invoke-RestMethod -Uri "http://127.0.0.1:8765/api/cases"
if (@($cases.cases | Where-Object { $_.case_number -eq "SYN-WIN-1" }).Count -ne 1) { Fail "the case created before the restart is not listed" }
Stop-Tree $third
$third.WaitForExit(30000) | Out-Null
Confirm-Step "10" (Get-Content -LiteralPath (Join-Path $logs "start-bat.out.txt") -Raw)

Write-Host "== also: a port that another program uses, and a mistake in the configuration, are each said in one sentence"
$held = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 8765)
$held.Start()
try {
    $taken = Start-Logged "port-taken" "cmd.exe" @("/c", "call `"$(Join-Path $scripts 'start-forai.bat')`" --no-browser < NUL") $Bundle
    if (-not $taken.WaitForExit(90000)) { Fail "start-forai.bat kept running although another program had the port" }
    $taken.WaitForExit()
} finally {
    $held.Stop()
}
$said = @(Get-Content -LiteralPath (Join-Path $logs "port-taken.err.txt") | Where-Object { $_.Trim() -ne "" })
Write-Host ("   the port is taken: exit code {0}: {1}" -f $taken.ExitCode, ($said -join " / "))
if ($taken.ExitCode -ne 5 -or $said.Count -ne 1 -or $said[0] -notmatch "Another program is using port 8765 on 127\.0\.0\.1") { Fail "start-forai.bat did not say in one sentence, with exit code 5, that another program uses the port" }
$mistake = Join-Path $logs "mistake.toml"
[System.IO.File]::WriteAllText($mistake, "sesion_hours = 3`n")
$mistaken = Start-Logged "config-mistake" "cmd.exe" @("/c", "call `"$(Join-Path $scripts 'start-forai.bat')`" --no-browser --config `"$mistake`" < NUL") $Bundle
if (-not $mistaken.WaitForExit(90000)) { Fail "start-forai.bat kept running with a key in its configuration that does not exist" }
$mistaken.WaitForExit()
$said = @(Get-Content -LiteralPath (Join-Path $logs "config-mistake.err.txt") | Where-Object { $_.Trim() -ne "" })
Write-Host ("   a key that does not exist: exit code {0}: {1}" -f $mistaken.ExitCode, ($said -join " / "))
if ($mistaken.ExitCode -ne 4 -or $said.Count -ne 1 -or $said[0] -notmatch "session_hours was probably meant") { Fail "start-forai.bat did not say in one sentence, with exit code 4, which key of the configuration does not exist" }

Write-Host "== Step 11. validate-forai.bat: known answers compared with what this installation gives"
$record = Join-Path $logs "validation record"
$run = Invoke-Script (Join-Path $scripts "validate-forai.bat") @("--record", $record)
if ($run.Code -ne 0) { Fail "validate-forai.bat ended with exit code $($run.Code)" }
Confirm-Step "11" $run.Said
$json = Join-Path $record "validation-record.json"
$html = Join-Path $record "validation-record.html"
if (-not (Test-Path -LiteralPath $json) -or -not (Test-Path -LiteralPath $html)) { Fail "the validation run wrote no record" }
$validation = Get-Content -LiteralPath $json -Raw -Encoding utf8 | ConvertFrom-Json
if ($validation.every_comparison_agreed -ne $true) { Fail "the record of the validation run does not say that every comparison agreed" }
if ("$($validation.installation.bundle_sha256sums)" -ne $listHash.ToLower()) { Fail "the record does not name the bundle it was made with" }
$digest = (Get-FileHash -LiteralPath $json -Algorithm SHA256).Hash.ToLower()
if ((Get-Content -LiteralPath $html -Raw -Encoding utf8) -notmatch $digest) { Fail "the page of the record does not hold the hash of the record" }
Write-Host ("   agreed: {0}   not looked at: {1}" -f $validation.counts.agreed, $validation.counts.'not looked at')
Write-Host "== Step 13. the record of the installation belongs to its page (looked at after step 8); completing and signing it is for people"
# The PowerShell script passes its parameters on: a data directory that exists is refused.
$refusal = Start-Logged "validate-ps1" "powershell.exe" @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$(Join-Path $scripts 'validate-forai.ps1')`"",
    "-DataDir", "`"$record`"", "-Record", "`"$(Join-Path $logs 'no record')`"") $Bundle
if (-not $refusal.WaitForExit(90000)) { Fail "validate-forai.ps1 did not refuse a data directory that exists" }
$refusal.WaitForExit()
$said = @(Get-Content -LiteralPath (Join-Path $logs "validate-ps1.err.txt") | Where-Object { $_.Trim() -ne "" })
Write-Host ("   validate-forai.ps1 on an existing data directory: exit code {0}: {1}" -f $refusal.ExitCode, ($said -join " / "))
if ($refusal.ExitCode -ne 2 -or $said.Count -ne 1 -or $said[0] -notmatch "exists already") { Fail "validate-forai.ps1 did not refuse a data directory that exists in one sentence" }

Write-Host "== also: scripts\demo.py (synthetic data, scripted fake model)"
$demoData = Join-Path (Split-Path -Parent $Bundle) "demo data"
$demo = Start-Logged "demo" (Join-Path $Bundle ".venv\Scripts\python.exe") @(
    "`"$(Join-Path $scripts 'demo.py')`"", "--port", "8799", "--data-dir", "`"$demoData`"", "--token-delay", "0") $Bundle
$deadline = (Get-Date).AddSeconds(300)
$ready = $false
while ((Get-Date) -lt $deadline -and -not $demo.HasExited) {
    $text = Get-Content -LiteralPath (Join-Path $logs "demo.out.txt") -Raw -ErrorAction SilentlyContinue
    if ($text -and $text -match "DEMONSTRATION MODE") { $ready = $true; break }
    Start-Sleep -Seconds 1
}
if (-not $ready) { Fail "the demonstration did not finish building its case" }
$cases = Invoke-RestMethod -Uri "http://127.0.0.1:8799/api/cases"
$uuid = $cases.cases[0].case_uuid
$facets = Invoke-RestMethod -Uri "http://127.0.0.1:8799/api/cases/$uuid/facets"
$verify = Invoke-RestMethod -Uri "http://127.0.0.1:8799/api/cases/$uuid/audit/verify"
$jobs = Invoke-RestMethod -Uri "http://127.0.0.1:8799/api/cases/$uuid/jobs"
Write-Host ("   records: {0}   verification ok: {1}   jobs: {2}" -f $facets.totals.artifacts, $verify.ok, (($jobs.jobs | ForEach-Object { "$($_.kind)=$($_.status)" }) -join ", "))
if ($facets.totals.artifacts -lt 1) { Fail "the demonstration case holds no records" }
if ($verify.ok -ne $true) { Fail "the demonstration case does not verify: $($verify | ConvertTo-Json -Depth 6 -Compress)" }
$bad = @($jobs.jobs | Where-Object { $_.status -ne "complete" })
if ($bad.Count) { Fail "jobs of the demonstration did not complete: $(($bad | ForEach-Object { "$($_.kind): $($_.status) $($_.error)" }) -join '; ')" }
# One file of every format that is read was imported, by the importer of that format.
$datasets = Invoke-RestMethod -Uri "http://127.0.0.1:8799/api/cases/$uuid/datasets"
$importers = @($datasets.datasets | ForEach-Object { $_.importer } | Sort-Object -Unique)
Write-Host ("   importers used: {0}" -f ($importers -join ", "))
foreach ($name in @("csv_generic", "json_generic", "text_lines", "sqlite_table", "xlsx_sheet", "xml_generic", "html_text", "email_message", "docx_paragraphs", "pdf_pages", "image_files")) {
    if ($importers -notcontains $name) { Fail "the demonstration imported no file with the importer $name" }
}
$empty = @($datasets.datasets | Where-Object { $_.record_count -lt 1 })
if ($empty.Count) { Fail "datasets of the demonstration hold no records: $(($empty | ForEach-Object { $_.name }) -join ', ')" }
# The comparison across the three evidence items of the demonstration.
$shared = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8799/api/cases/$uuid/correlation/identifiers" `
    -Headers @{ "X-ForAI-Request" = "1" } -ContentType "application/json" -Body "{}"
Write-Host ("   identifiers in more than one evidence item: {0}   records with no item, left out: {1}" -f $shared.total, $shared.records_left_out)
if (@($shared.units).Count -ne 3 -or $shared.total -lt 1 -or $shared.records_left_out -lt 1) { Fail "the comparison across evidence items of the demonstration is not what its data gives" }
# The stored report of the demonstration, and its four files as written on this machine.
$reports = Invoke-RestMethod -Uri "http://127.0.0.1:8799/api/cases/$uuid/reports"
if (@($reports.reports).Count -ne 1) { Fail "the demonstration case does not hold its one stored report" }
$report = $reports.reports[0]
$written = @()
foreach ($format in @("html", "docx", "csv", "json")) {
    $file = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8799/api/cases/$uuid/reports/$($report.report_uuid)/files" `
        -Headers @{ "X-ForAI-Request" = "1" } -ContentType "application/json" -Body "{`"format`": `"$format`"}"
    $target = Join-Path $logs $file.file_name
    Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8799$($file.download_url)" -OutFile $target
    $hash = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLower()
    if ($hash -ne $file.sha256) { Fail "the $format file of the report differs from the hash the server gave" }
    if ($format -eq "json" -and $hash -ne $report.content_sha256) { Fail "the JSON file of the report is not the stored report" }
    $written += "$format=$($file.size_bytes)"
}
Write-Host ("   report files (bytes): {0}" -f ($written -join ", "))
$after = Invoke-RestMethod -Uri "http://127.0.0.1:8799/api/cases/$uuid/audit/verify"
if ($after.ok -ne $true -or $after.reports_checked -ne 1) { Fail "the demonstration case does not verify after its report files were written" }
Stop-Tree $demo
$demo.WaitForExit(30000) | Out-Null

Write-Host "== also: after all of this the program files are still those of the list"
$check = Invoke-CheckWithoutPython $Bundle @("-ListSha256", $listHash)
if ($check.Code -ne 0) { Fail "the bundle is not as it was built after it was used" }

if ($Archive -ne "") {
    Write-Host "== Step U3. a copy of the data directory, with the workbench stopped"
    $data = Join-Path $Bundle "forai-data"
    Copy-Item -LiteralPath $data -Destination (Join-Path $logs "copy of the data") -Recurse
    Write-Host "== Step U4. the steps 5 to 8 in a new folder (the same version again)"
    $updated = Join-Path (Join-Path $Folder "updated") ([System.IO.Path]::GetFileNameWithoutExtension($Archive))
    & powershell.exe -NoProfile -Command "Expand-Archive -LiteralPath '$Archive' -DestinationPath '$(Split-Path -Parent $updated)'"
    $check = Invoke-CheckWithoutPython $updated @("-ListSha256", $listHash)
    if ($check.Code -ne 0) { Fail "check-bundle.bat in the new folder ended with exit code $($check.Code)" }
    Confirm-Step "6" $check.Said
    $install = Invoke-Script (Join-Path $updated "scripts\install-offline.bat") @("-Python", $Python, "-ListSha256", $listHash)
    if ($install.Code -ne 0) { Fail "install-offline.bat in the new folder ended with exit code $($install.Code)" }
    Confirm-Step "8" $install.Said
    Write-Host "== Step U5. forai.toml of the old folder, with the full path of the data directory"
    $settings = Get-Content -LiteralPath (Join-Path $Bundle "forai.toml") -Raw -Encoding utf8
    $settings = [regex]::Replace($settings, '(?m)^data_dir = "[^"]*"', { "data_dir = `"$($data.Replace('\', '/'))`"" })
    [System.IO.File]::WriteAllText((Join-Path $updated "forai.toml"), $settings)
    Write-Host "== Step U6. start-forai.bat in the new folder"
    $after = Start-Logged "start-updated" "cmd.exe" @("/c", "call `"$(Join-Path $updated 'scripts\start-forai.bat')`" --no-browser < NUL") $updated
    if (-not (Wait-Health 8765 120 $after)) { Fail "the workbench in the new folder did not answer" }
    $kept = @((Invoke-RestMethod -Uri "http://127.0.0.1:8765/api/cases").cases | Where-Object { $_.case_number -eq "SYN-WIN-1" })
    if ($kept.Count -ne 1) { Fail "the case is not listed after the update" }
    Write-Host "== Step U7. the case opens and verifies"
    $verify = Invoke-RestMethod -Uri "http://127.0.0.1:8765/api/cases/$($kept[0].case_uuid)/audit/verify"
    Write-Host ("   verification ok: {0}   log entries: {1}" -f $verify.ok, $verify.entries)
    if ($verify.ok -ne $true -or $verify.entries -lt 1) { Fail "the case does not verify after the update" }
    Stop-Tree $after
    $after.WaitForExit(30000) | Out-Null
    Confirm-Step "U6" (Get-Content -LiteralPath (Join-Path $logs "start-updated.out.txt") -Raw)
    Write-Host "== Step U8. a validation run in the new folder"
    $run = Invoke-Script (Join-Path $updated "scripts\validate-forai.bat") @("--record", (Join-Path $logs "validation after update"))
    if ($run.Code -ne 0) { Fail "validate-forai.bat in the new folder ended with exit code $($run.Code)" }
    Confirm-Step "11" $run.Said
} else { Write-Host "== SKIPPED: steps 5 and U3 to U8, which need the archive (-Archive)" }

Write-Host "All Windows install checks passed."
exit 0
