#requires -version 5.1
<#[.SYNOPSIS
  Offline Windows builder syntax and dependency-contract regression check.
  Does not launch WSL, install packages, or create an ISO.
#>
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).ProviderPath
$names = @('Build-AIMOS-ISO-Windows.ps1', 'Build-AIMOS-ISO-Windows-r49.ps1')
$blobs = @()
foreach ($name in $names) {
    $file = Join-Path $root $name
    $tokens = $null
    $parseErrors = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($file, [ref]$tokens, [ref]$parseErrors)
    if (@($parseErrors).Count -gt 0) {
        throw "PowerShell parsing failed for $name : $($parseErrors -join '; ')"
    }
    $source = Get-Content -LiteralPath $file -Raw
    $mapMatch = [regex]::Match($source, '(?s)\$script:LinuxCommandPaths\s*=\s*@\{(?<body>.*?)\}')
    if (-not $mapMatch.Success) { throw "LinuxCommandPaths map not found: $name" }
    $map = @{}
    foreach ($pair in [regex]::Matches($mapMatch.Groups['body'].Value, "(?m)^\s*'(?<key>[^']+)'\s*=\s*'(?<path>/[^']+)'")) {
        $key = $pair.Groups['key'].Value
        if ($map.ContainsKey($key)) { throw "Duplicate WSL dependency map entry: $key" }
        $map[$key] = $pair.Groups['path'].Value
    }
    $required = @()
    foreach ($exp in @('(?s)\$requiredLinuxCommands\s*=\s*@\((?<body>.*?)\)', '(?s)\$requiredLinuxCommands\s*\+=\s*@\((?<body>.*?)\)')) {
        $listMatch = [regex]::Match($source, $exp)
        if (-not $listMatch.Success) { throw "Missing required command declaration: $name" }
        foreach ($item in [regex]::Matches($listMatch.Groups['body'].Value, "'([^']+)'")) {
            $required += $item.Groups[1].Value
        }
    }
    if (-not $required -or -not $map.Count) { throw "Empty required dependency contract: $name" }
    foreach ($command in $required) {
        if (-not $map.ContainsKey($command)) { throw "Unmapped Linux command in $name : $command" }
    }
    if ($map['git'] -cne '/usr/bin/git') { throw "git mapping invalid: $($map['git'])" }
    if (-not ($source -match "'git'\s*,?\s*'mmdebstrap'")) { throw 'git is no longer required in Linux dependency preflight' }
    if (-not ($source -match "'tar',\s*'git'\s*,?\s*'mmdebstrap'")) { throw 'git is missing from apt install dependencies' }
    $blobs += $source
    Write-Host "PASS $name : $($required.Count) required commands mapped to executables."
}
if ($blobs[0] -cne $blobs[1]) { throw 'Windows builder entrypoints have diverged.' }
Write-Host 'PASS Windows dependency-map regression and PowerShell syntax.' -ForegroundColor Green
