<#
.SYNOPSIS
    Check an offline bundle against its list SHA256SUMS.txt, before anything is installed.
.DESCRIPTION
    Needs nothing but Windows itself (Windows PowerShell 5.1): no Python, no network. Nothing is
    written or changed. The same check as scripts\verify_bundle.py, which describes what counts
    as a problem; the two use the same words. The list itself is checked by its SHA-256 alone:
    compare it with the one written down when the bundle was built, or give that with -ListSha256.
    Exit code 0: no problem. 1: at least one. 2: the check could not be made.
.PARAMETER ListSha256
    The SHA-256 of SHA256SUMS.txt written down when the bundle was built.
.PARAMETER Bundle
    The folder of the bundle. Default: the one this script is in.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\check-bundle.ps1
#>
param(
    [string]$ListSha256 = "",
    [string]$Bundle = ""
)
$ErrorActionPreference = "Stop"
$listName = "SHA256SUMS.txt"
$manifestName = "BUNDLE_MANIFEST.json"
$codeDirs = @("backend/", "frontend/", "samples/", "scripts/", "wheels/")
$ordinal = [System.StringComparison]::Ordinal

# The types of .NET are used and not Get-FileHash or ConvertFrom-Json: started from PowerShell 7, Windows PowerShell
# looks for its modules in the wrong folder and may not find such commands.
function Get-Sha256([string]$path) {
    $algorithm = [System.Security.Cryptography.SHA256CryptoServiceProvider]::new()
    $stream = [System.IO.File]::Open($path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)
    try { return [System.BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace("-", "").ToLowerInvariant() }
    finally { $stream.Dispose(); $algorithm.Dispose() }
}
function Get-Shown([string]$text) {
    # One line of characters that can be seen: names come from the bundle that is checked.
    return [regex]::Replace($text, '[\p{Cc}\p{Cf}\p{Cn}\p{Co}\u2028\u2029]', { param($found) "[U+{0:X4}]" -f [int][char]$found.Value })
}
function Test-PlainName([string]$name) {
    if ($name -match '[\x00-\x1f\x7f\\:*?"<>|]') { return $false }
    foreach ($part in $name.Split([char]"/")) {
        if ($part -eq "" -or $part.EndsWith(".", $ordinal) -or $part.EndsWith(" ", $ordinal)) { return $false }
    }
    return $true
}

$cannot = ""
try {
    if ($Bundle -eq "") { $Bundle = Join-Path $PSScriptRoot ".." }
    $root = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Bundle)
    $root = [System.IO.Path]::GetFullPath($root).TrimEnd([char]"\", [char]"/") + [System.IO.Path]::DirectorySeparatorChar
    $expected = ($ListSha256 -replace '\s', '').ToLowerInvariant()
    if ($expected -ne "" -and $expected -cnotmatch '\A[0-9a-f]{64}\z') {
        $cannot = "the SHA-256 given is not 64 of the characters 0 to 9 and a to f"; throw $cannot
    }
    if ([System.IO.File]::Exists($root + "BUNDLE_INCOMPLETE.txt")) {
        $cannot = "it holds BUNDLE_INCOMPLETE.txt, so that building it did not end; build it again"; throw $cannot
    }
    $listFile = $root + $listName
    if (-not [System.IO.File]::Exists($listFile)) {
        $cannot = "its list $listName cannot be read in $root"; throw $cannot
    }
    $listHash = Get-Sha256 $listFile
    $bytes = [System.IO.File]::ReadAllBytes($listFile)
    try { $text = [System.Text.UTF8Encoding]::new($false, $true).GetString($bytes) }
    catch { $cannot = "its list $listName is not text in UTF-8"; throw $cannot }

    $problems = [System.Collections.Generic.List[string]]::new()
    $listed = [System.Collections.Generic.Dictionary[string, string]]::new([System.StringComparer]::Ordinal)
    $order = [System.Collections.Generic.List[string]]::new()
    $seen = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    $tops = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::Ordinal)
    $lines = $text.Split([char]"`n")
    $last = $lines.Count
    if ($lines[$last - 1] -eq "") { $last-- }
    for ($i = 0; $i -lt $last; $i++) {
        $line = $lines[$i]
        if ($line.EndsWith("`r", $ordinal)) { $line = $line.Substring(0, $line.Length - 1) }
        $number = $i + 1
        if ($line -cnotmatch '\A([0-9a-f]{64})  ([^\n]+)\z') {
            $problems.Add("refused   line $number of $listName is not a hash and a name"); continue
        }
        $digest = $Matches[1]; $name = $Matches[2]
        if (-not (Test-PlainName $name)) {
            $problems.Add("refused   $(Get-Shown $name) (line $number) is no plain path inside the bundle")
        } elseif (-not $seen.Add($name)) {
            $problems.Add("refused   $(Get-Shown $name) (line $number) stands in the list twice")
        } else {
            $listed.Add($name, $digest); $order.Add($name)
            $slash = $name.IndexOf([char]"/")
            if ($slash -gt 0) { [void]$tops.Add($name.Substring(0, $slash)) }
        }
    }
    if ($order.Count -eq 0) { $cannot = "its list $listName names no file"; throw $cannot }

    $counted = ""
    foreach ($name in $order) {
        $path = $root + $name.Replace([char]"/", [System.IO.Path]::DirectorySeparatorChar)
        if (-not [System.IO.File]::Exists($path)) {
            $problems.Add("missing   $(Get-Shown $name)")
        } elseif ((Get-Sha256 $path) -cne $listed[$name]) {
            $problems.Add("modified  $(Get-Shown $name)")
        } elseif ($name -ceq $manifestName) {
            # Read as the builder writes it: a line of its own. (Its contents are those of the list.)
            $counted = [regex]::Match([System.IO.File]::ReadAllText($path), '\n "files": ([0-9]+)\r?\n').Groups[1].Value
        }
    }

    $unlisted = [System.Collections.Generic.List[string]]::new()
    $noted = [System.Collections.Generic.List[string]]::new()
    $stack = [System.Collections.Generic.Stack[string]]::new()
    $stack.Push("")
    while ($stack.Count -gt 0) {
        $inside = $stack.Pop()
        $folder = [System.IO.DirectoryInfo]::new($root + $inside.Replace([char]"/", [System.IO.Path]::DirectorySeparatorChar))
        foreach ($entry in $folder.GetFileSystemInfos()) {
            $name = $inside + $entry.Name
            $isFolder = [bool]($entry.Attributes -band [System.IO.FileAttributes]::Directory)
            $isLink = [bool]($entry.Attributes -band [System.IO.FileAttributes]::ReparsePoint)
            $where = $noted
            foreach ($dir in $codeDirs) {
                if (($name + "/").StartsWith($dir, [System.StringComparison]::OrdinalIgnoreCase)) { $where = $unlisted }
            }
            if ($isFolder -and $isLink) {
                $where.Add("unlisted  $(Get-Shown $name) (a link to a folder; not looked into)")
            } elseif ($isFolder -and $inside -eq "" -and [object]::ReferenceEquals($where, $noted) -and -not $tops.Contains($name)) {
                $noted.Add("unlisted  $(Get-Shown $name) (a folder; not looked into)")
            } elseif ($isFolder) {
                $stack.Push($name + "/")
            } elseif (-not $listed.ContainsKey($name) -and $name -cne $listName) {
                $where.Add("unlisted  $(Get-Shown $name)")
            }
        }
    }
    $unlisted.Sort([System.StringComparer]::Ordinal)
    $noted.Sort([System.StringComparer]::Ordinal)
    $problems.AddRange($unlisted)
    if ($counted -cne "$($order.Count)") {
        $problems.Add("list      $listName names $($order.Count) files, and $manifestName does not say that it is so many")
    }
    if ($expected -ne "" -and $expected -cne $listHash) {
        $problems.Add("list      $listName has not the SHA-256 that was given")
    }

    foreach ($line in $problems) { Write-Host $line }
    foreach ($line in $noted) { Write-Host "note: ${line}: not part of the bundle, not checked" }
    Write-Host "SHA-256 of ${listName}: $listHash"
    Write-Host "$($order.Count) files listed, $($problems.Count) problem(s)"
    if ($problems.Count -gt 0) {
        if (@($problems | Where-Object { $_.Contains("__pycache__/") }).Count -gt 0) {
            Write-Host "Files in folders named __pycache__ are written by Python when a program of the bundle is started by hand; delete these folders and check again."
        }
        Write-Host "This is not the bundle as it was built: do not install it; copy it again."
        exit 1
    }
    if ($expected -ne "") {
        Write-Host "Every file is as the list says. The list has the SHA-256 that was given."
    } else {
        Write-Host "Every file is as the list says. Now compare the SHA-256 of the list above with the one written down when the bundle was built: nothing else checks the list."
    }
    exit 0
} catch {
    if ($cannot -eq "") { $cannot = "a file or folder cannot be read ($("$($_.Exception.Message)" -replace '\s+', ' '))" }
    Write-Host "The bundle could not be checked: $cannot."
    exit 2
}
