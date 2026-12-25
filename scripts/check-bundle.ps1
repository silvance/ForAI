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
# What Windows runs when a command's name is typed, or a program loads when it starts; and Python.
$run = @(".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msc",
    ".dll", ".pyd", ".py", ".pyc", ".pth")
$largest = 1048576          # bytes of the list, and of the manifest
$ordinal = [System.StringComparison]::Ordinal
$anyCase = [System.StringComparison]::OrdinalIgnoreCase

# The types of .NET are used and not Get-FileHash or ConvertFrom-Json: started from PowerShell 7, Windows PowerShell
# looks for its modules in the wrong folder and may not find such commands.
function Get-Sha256([string]$path) {
    $algorithm = [System.Security.Cryptography.SHA256CryptoServiceProvider]::new()
    $stream = [System.IO.File]::Open($path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)
    try { return [System.BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace("-", "").ToLowerInvariant() }
    finally { $stream.Dispose(); $algorithm.Dispose() }
}
function Test-Same([string]$one, [string]$other) {
    # -eq and -ne compare text as a language does and pass over characters that cannot be seen: "" -eq [char]0xAD is true.
    return [string]::Equals($one, $other, $ordinal)
}
function Get-Shown([string]$text) {
    # One line of characters that can be seen: names come from the bundle that is checked.
    if ([regex]::IsMatch($text, '\A[ -~]*\z')) { return $text }
    $shown = [System.Text.StringBuilder]::new()
    for ($at = 0; $at -lt $text.Length; $at++) {
        $code = [int]$text[$at]
        if ($at + 1 -lt $text.Length -and [char]::IsSurrogatePair($text[$at], $text[$at + 1])) {
            $code = [char]::ConvertToUtf32($text[$at], $text[$at + 1]); $at++
        }
        if ($code -ge 0x20 -and $code -le 0x7E) { [void]$shown.Append([char]$code) }
        else { [void]$shown.Append([string]::Format("[U+{0:X4}]", $code)) }
    }
    return $shown.ToString()
}
function Test-PlainName([string]$name) {
    if ([regex]::IsMatch($name, '[^ -~]|[\\:*?"<>|]')) { return $false }
    foreach ($part in $name.Split([char]"/")) {
        if ($part.Length -eq 0 -or $part.EndsWith(".", $ordinal) -or $part.EndsWith(" ", $ordinal)) { return $false }
    }
    return $true
}

# The manifest as the builder writes it, to the byte: the same lines as in scripts\verify_bundle.py.
$textForm = '"(?:[ !#-\[\]-~]|\\["\\bfnrt]|\\u(?:000[0-7bef]|001[0-9a-f]|007f|00[89a-f][0-9a-f]' +
    '|0[1-9a-f][0-9a-f]{2}|[1-9a-f][0-9a-f]{3}))*"'
$hashForm = '"[0-9a-f]{64}"'
$wheelForm = '\n   "file": TEXT,\n   "name": TEXT,\n   "version": TEXT,\n   "sha256": HASH'
$form = (
    '\{\n "manifest": "offline bundle of ForAI Workbench",\n "format": 2,\n' +
    ' "workbench": TEXT,\n "commit": TEXT,\n' +
    ' "differs_from_commit": \[(?:\n  TEXT(?:,\n  TEXT)*\n )?\],\n' +
    ' "target": \{\n  "platforms": \[\n   TEXT(?:,\n   TEXT)*\n  \],\n  "python": "3\.[1-9][0-9]"\n \},\n' +
    ' "lock_files": \{\n  "backend/requirements\.lock\.txt": HASH' +
    '(?:,\n  "frontend/package-lock\.json": HASH)?\n \},\n' +
    ' "user_interface": \{\n  "folder": "frontend/dist",\n  "files": (?:0|[1-9][0-9]{0,5}),\n' +
    '  "sha256": HASH,\n  "note": TEXT\n \},\n' +
    ' "wheels": \[(?:\n  \{WHEEL\n  \}(?:,\n  \{WHEEL\n  \})*\n )?\],\n "files": ([1-9][0-9]{0,5})\n\}\n'
).Replace("WHEEL", $wheelForm).Replace("TEXT", $textForm).Replace("HASH", $hashForm)

$cannot = ""
try {
    if ($Bundle.Length -eq 0) { $Bundle = Join-Path $PSScriptRoot ".." }
    $root = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Bundle)
    $root = [System.IO.Path]::GetFullPath($root).TrimEnd([char]"\", [char]"/") + [System.IO.Path]::DirectorySeparatorChar
    $expected = [regex]::Replace($ListSha256, '[ \t\r\n]', '').ToLowerInvariant()
    if ($expected.Length -gt 0 -and -not [regex]::IsMatch($expected, '\A[0-9a-f]{64}\z')) {
        $cannot = "the SHA-256 given is not 64 of the characters 0 to 9 and a to f"; throw $cannot
    }
    if ([System.IO.File]::Exists($root + "BUNDLE_INCOMPLETE.txt") -or [System.IO.Directory]::Exists($root + "BUNDLE_INCOMPLETE.txt")) {
        $cannot = "it holds BUNDLE_INCOMPLETE.txt, so that building it did not end; build it again"; throw $cannot
    }
    $listFile = $root + $listName
    if (-not [System.IO.File]::Exists($listFile)) {
        $cannot = "its list $listName cannot be read in $($root.Substring(0, $root.Length - 1))"; throw $cannot
    }
    if ([System.IO.FileInfo]::new($listFile).Length -gt $largest) {
        $cannot = "its list $listName is larger than a list of the builder"; throw $cannot
    }
    $listHash = Get-Sha256 $listFile
    $bytes = [System.IO.File]::ReadAllBytes($listFile)
    try { $text = [System.Text.UTF8Encoding]::new($false, $true).GetString($bytes) }
    catch { $cannot = "its list $listName is not text in UTF-8"; throw $cannot }

    $problems = [System.Collections.Generic.List[string]]::new()
    $listed = [System.Collections.Generic.Dictionary[string, string]]::new([System.StringComparer]::Ordinal)
    $order = [System.Collections.Generic.List[string]]::new()
    # Without regard to capital letters. Only plain names get here, whose letters are A to Z.
    $seen = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    $tops = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    $lines = $text.Split([char]"`n")
    $last = $lines.Count
    if ($lines[$last - 1].Length -eq 0) { $last-- }
    for ($i = 0; $i -lt $last; $i++) {
        $line = $lines[$i]
        if ($line.EndsWith("`r", $ordinal)) { $line = $line.Substring(0, $line.Length - 1) }
        $number = $i + 1
        $found = [regex]::Match($line, '\A([0-9a-f]{64})  ([^\n]+)\z')
        if (-not $found.Success) {
            $problems.Add("refused   line $number of $listName is not a hash and a name"); continue
        }
        $digest = $found.Groups[1].Value; $name = $found.Groups[2].Value
        if (-not (Test-PlainName $name)) {
            $problems.Add("refused   $(Get-Shown $name) (line $number) is no plain path inside the bundle")
        } elseif (-not $seen.Add($name)) {
            $problems.Add("refused   $name (line $number) stands in the list twice")
        } else {
            $listed.Add($name, $digest); $order.Add($name)
            $slash = $name.IndexOf([char]"/")
            if ($slash -gt 0) { [void]$tops.Add($name.Substring(0, $slash)) }
        }
    }
    if ($order.Count -eq 0) { $cannot = "its list $listName names no file"; throw $cannot }

    $counted = ""
    $isForm = $true
    foreach ($name in $order) {
        $path = $root + $name.Replace([char]"/", [System.IO.Path]::DirectorySeparatorChar)
        if (-not [System.IO.File]::Exists($path)) {
            $problems.Add("missing   $name")
        } elseif (-not (Test-Same (Get-Sha256 $path) $listed[$name])) {
            $problems.Add("modified  $name")
        } elseif (Test-Same $name $manifestName) {
            $isForm = $false
            if ([System.IO.FileInfo]::new($path).Length -le $largest) {
                # Byte for byte: one character for each byte, and no byte order mark is taken away.
                $manifest = [System.Text.Encoding]::GetEncoding(28591).GetString([System.IO.File]::ReadAllBytes($path))
                $found = [regex]::Match($manifest, "\A(?:$form)\z")
                if ($found.Success) { $isForm = $true; $counted = $found.Groups[1].Value }
            }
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
            $said = Get-Shown $name     # only characters from space to ~: what ignores case below does so for A to Z only
            $isFolder = [bool]($entry.Attributes -band [System.IO.FileAttributes]::Directory)
            $isLink = [bool]($entry.Attributes -band [System.IO.FileAttributes]::ReparsePoint)
            $where = $noted
            foreach ($dir in $codeDirs) {
                if (($said + "/").StartsWith($dir, $anyCase)) { $where = $unlisted }
            }
            if ($isFolder -and $isLink) {
                $where.Add("unlisted  $said (a link to a folder; not looked into)")
            } elseif ($isFolder -and ($said.EndsWith(".", $ordinal) -or $said.EndsWith(" ", $ordinal))) {
                $unlisted.Add("unlisted  $said (a folder that Windows takes for another; not looked into)")
            } elseif ($isFolder -and $inside.Length -eq 0 -and [object]::ReferenceEquals($where, $noted) -and -not $tops.Contains($said)) {
                $noted.Add("unlisted  $said (a folder; not looked into)")
            } elseif ($isFolder) {
                $stack.Push($name + "/")
            } elseif (-not $listed.ContainsKey($name) -and -not (Test-Same $name $listName)) {
                $bare = $said.TrimEnd([char]".", [char]" ")
                foreach ($ending in $run) { if ($bare.EndsWith($ending, $anyCase)) { $where = $unlisted } }
                $where.Add("unlisted  $said")
            }
        }
    }
    $unlisted.Sort([System.StringComparer]::Ordinal)
    $noted.Sort([System.StringComparer]::Ordinal)
    $problems.AddRange($unlisted)
    if (-not $isForm) {
        $problems.Add("list      $manifestName is not as the builder writes it")
    } elseif (-not (Test-Same $counted "$($order.Count)")) {
        $problems.Add("list      $listName names $($order.Count) files, and $manifestName does not say that it is so many")
    }
    if ($expected.Length -gt 0 -and -not (Test-Same $expected $listHash)) {
        $problems.Add("list      $listName has not the SHA-256 that was given")
    }

    foreach ($line in $problems) { Write-Host $line }
    foreach ($line in $noted) { Write-Host "note: ${line}: not part of the bundle, not checked" }
    Write-Host "SHA-256 of ${listName}: $listHash"
    $others = ""
    if ($unlisted.Count + $noted.Count -gt 0) { $others = "; $($unlisted.Count + $noted.Count) thing(s) in this folder are not of the bundle" }
    Write-Host "$($order.Count) files listed, $($problems.Count) problem(s)$others"
    if ($problems.Count -gt 0) {
        foreach ($line in $problems) {
            if ($line.Contains("__pycache__/")) {
                Write-Host "Files in folders named __pycache__ are written by Python when a program of the bundle is started by hand; delete these folders and check again."
                break
            }
        }
        Write-Host "This is not the bundle as it was built: do not install it; copy it again."
        exit 1
    }
    if ($expected.Length -gt 0) {
        Write-Host "Every file is as the list says. The list has the SHA-256 that was given."
    } else {
        Write-Host "Every file is as the list says. Now compare the SHA-256 of the list above with the one written down when the bundle was built: nothing else checks the list."
    }
    exit 0
} catch {
    if ($cannot.Length -eq 0) { $cannot = "a file or folder cannot be read ($([regex]::Replace("$($_.Exception.Message)", '\s+', ' ')))" }
    Write-Host "The bundle could not be checked: $cannot."
    exit 2
}
