<#
.SYNOPSIS
    Runs the Windows scripts of an offline bundle the way an examiner would: install,
    make the first account and reset its password by command, start, try to start a
    second copy, stop, start again, compare known answers, then the demonstration.
    Used by .github/workflows/tests.yml; it can be run by hand on a Windows machine too:
        pwsh .github\scripts\windows-install-check.ps1 -Bundle "C:\path to\offline-bundle"
    Synthetic data and the scripted fake model only.
#>
param(
    [Parameter(Mandatory = $true)][string]$Bundle,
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

if ($Python -eq "") { $Python = (Get-Command python).Source }
$scripts = Join-Path $Bundle "scripts"

Write-Host "== 1. install-offline.bat"
$env:FORAI_NO_PAUSE = "1"
& (Join-Path $scripts "install-offline.bat") -Python $Python
if ($LASTEXITCODE -ne 0) { Fail "install-offline.bat ended with exit code $LASTEXITCODE" }
if (-not (Test-Path -LiteralPath (Join-Path $Bundle ".venv\Scripts\python.exe"))) { Fail "no virtual environment was created" }
if (-not (Test-Path -LiteralPath (Join-Path $Bundle "forai.toml"))) { Fail "forai.toml was not created" }

Write-Host "== 2. install-offline.bat a second time (must reuse the environment)"
& (Join-Path $scripts "install-offline.bat") -Python $Python
if ($LASTEXITCODE -ne 0) { Fail "the second run of install-offline.bat ended with exit code $LASTEXITCODE" }

Write-Host "== 2b. install-offline.bat without -Python (the Python launcher, as on a double-click)"
$version = "3.12"
$targetLine = Get-Content -LiteralPath (Join-Path $Bundle "BUNDLE_TARGET.txt") | Where-Object { $_ -like "python=*" } | Select-Object -First 1
if ($targetLine) { $version = $targetLine.Substring(7).Trim() }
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

Write-Host "== 2c. the first account and a new password, made by commands on the server machine"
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

Write-Host "== 3. start-forai.ps1"
$first = Start-Logged "start-ps1" "powershell.exe" @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$(Join-Path $scripts 'start-forai.ps1')`"", "-NoBrowser") $Bundle
if (-not (Wait-Health 8765 120 $first)) { Fail "the workbench did not answer on 127.0.0.1:8765" }
$page = Invoke-WebRequest -Uri "http://127.0.0.1:8765/" -UseBasicParsing
if ($page.Content -notmatch 'id="root"') { Fail "the user interface was not served" }
$headers = @{ "X-ForAI-Request" = "1" }
Invoke-RestMethod -Method Put -Uri "http://127.0.0.1:8765/api/settings/examiner" -Headers $headers `
    -ContentType "application/json" -Body '{"name":"Check Examiner","examiner_id":"CHK-1","organization":"Lab"}' | Out-Null
$case = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8765/api/cases" -Headers $headers `
    -ContentType "application/json" -Body '{"case_number":"SYN-WIN-1","name":"Install check (synthetic)"}'
if (-not $case.case_uuid) { Fail "a case could not be created" }
if (-not (Test-Path -LiteralPath (Join-Path $Bundle "forai-data\registry.db"))) { Fail "the data directory is not where forai.toml says" }

Write-Host "== 4. a second copy on the same data directory must refuse to start"
$second = Start-Logged "second-bat" "cmd.exe" @("/c", "call `"$(Join-Path $scripts 'start-forai.bat')`" --no-browser < NUL") $Bundle
if (-not $second.WaitForExit(90000)) { Fail "the second copy kept running" }
if ($second.ExitCode -eq 0) { Fail "the second copy ended with exit code 0" }
$said = (Get-Content -LiteralPath (Join-Path $logs "second-bat.out.txt"), (Join-Path $logs "second-bat.err.txt") -ErrorAction SilentlyContinue) -join "`n"
if ($said -notmatch "already running on the data directory") { Fail "the second copy did not say that another one is running" }
if (-not (Wait-Health 8765 10 $first)) { Fail "the first copy stopped answering after the second was refused" }

Write-Host "== 5. stop it, then start-forai.bat (the lock of a stopped copy must not remain)"
Stop-Tree $first
$first.WaitForExit(30000) | Out-Null
$third = Start-Logged "start-bat" "cmd.exe" @("/c", "call `"$(Join-Path $scripts 'start-forai.bat')`" --no-browser < NUL") $Bundle
if (-not (Wait-Health 8765 120 $third)) { Fail "start-forai.bat did not bring the workbench up after the first copy was stopped" }
$cases = Invoke-RestMethod -Uri "http://127.0.0.1:8765/api/cases"
if (@($cases.cases | Where-Object { $_.case_number -eq "SYN-WIN-1" }).Count -ne 1) { Fail "the case created before the restart is not listed" }
Stop-Tree $third
$third.WaitForExit(30000) | Out-Null

Write-Host "== 5b. validate-forai.bat: known answers compared with what this installation gives"
$record = Join-Path $logs "validation record"
& (Join-Path $scripts "validate-forai.bat") --record $record
if ($LASTEXITCODE -ne 0) { Fail "validate-forai.bat ended with exit code $LASTEXITCODE" }
$json = Join-Path $record "validation-record.json"
$html = Join-Path $record "validation-record.html"
if (-not (Test-Path -LiteralPath $json) -or -not (Test-Path -LiteralPath $html)) { Fail "the validation run wrote no record" }
$validation = Get-Content -LiteralPath $json -Raw -Encoding utf8 | ConvertFrom-Json
if ($validation.every_comparison_agreed -ne $true) { Fail "the record of the validation run does not say that every comparison agreed" }
if ("$($validation.installation.bundle_sha256sums)" -notmatch "^[0-9a-f]{64}$") { Fail "the record does not name the bundle it was made with" }
$digest = (Get-FileHash -LiteralPath $json -Algorithm SHA256).Hash.ToLower()
if ((Get-Content -LiteralPath $html -Raw -Encoding utf8) -notmatch $digest) { Fail "the page of the record does not hold the hash of the record" }
Write-Host ("   agreed: {0}   not looked at: {1}" -f $validation.counts.agreed, $validation.counts.'not looked at')
# The PowerShell script passes its parameters on: a data directory that exists is refused.
$refusal = Start-Logged "validate-ps1" "powershell.exe" @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$(Join-Path $scripts 'validate-forai.ps1')`"",
    "-DataDir", "`"$record`"", "-Record", "`"$(Join-Path $logs 'no record')`"") $Bundle
if (-not $refusal.WaitForExit(90000)) { Fail "validate-forai.ps1 did not refuse a data directory that exists" }
$refusal.WaitForExit()
$said = @(Get-Content -LiteralPath (Join-Path $logs "validate-ps1.err.txt") | Where-Object { $_.Trim() -ne "" })
Write-Host ("   validate-forai.ps1 on an existing data directory: exit code {0}: {1}" -f $refusal.ExitCode, ($said -join " / "))
if ($refusal.ExitCode -ne 2 -or $said.Count -ne 1 -or $said[0] -notmatch "exists already") { Fail "validate-forai.ps1 did not refuse a data directory that exists in one sentence" }

Write-Host "== 6. scripts\demo.py (synthetic data, scripted fake model)"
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

Write-Host "All Windows install checks passed."
exit 0
