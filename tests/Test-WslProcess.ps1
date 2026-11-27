#requires -version 5.1
# Run with a fake native wsl.exe placed first on PATH. Does not start WSL.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$TestDirectory)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
$source = Join-Path $PSScriptRoot '..\Build-AIMOS-ISO-Windows.ps1'
$tokens = $null
$errors = $null
$tree = [System.Management.Automation.Language.Parser]::ParseFile($source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors -join '; ') }
$node = $tree.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-WslProcess'}, $true)
Invoke-Expression $node.Extent.Text
function Assert($Condition, $Message) { if (-not $Condition) { throw $Message } }
$secret = 'private-test-password'
$log = Join-Path $TestDirectory 'failure output.log'
$result = Invoke-WslProcess -Arguments @('failure', 'path with spaces', 'literal$;text') -LogPath $log -RedactSecrets @($secret) -CaptureOutput
Assert ($result.ExitCode -eq 127) 'Native exit 127 was not preserved'
Assert ($result.LastOutput.Count -eq 50) 'Tail must be bounded to 50 lines'
Assert ($result.Output.Count -ge 102) 'Both native streams must be captured'
$text = [IO.File]::ReadAllText($log)
Assert ($text.Contains('mock-child: missing-tool: command not found')) 'Missing original stderr'
Assert ($text.Contains('line-0') -and $text.Contains('line-99')) 'Full stream was truncated'
Assert (-not $text.Contains($secret)) 'Credential leaked into persisted log'
Assert ($text.Contains('[REDACTED]')) 'Credential redaction did not execute'
Assert ($text.Contains('WSL exit code: 127')) 'Missing final exit code in log'
Assert ($text.Contains('path with spaces') -and $text.Contains('literal$;text')) 'Arguments changed in transit'
Assert (($result.Output -join "`n").IndexOf($secret) -eq -1) 'Credential leaked into captured output'
Assert ($ErrorActionPreference -eq 'Stop') 'Error preference was not restored'
$result = Invoke-WslProcess -Arguments @('success') -CaptureOutput
Assert ($result.ExitCode -eq 0) 'Native success was not preserved'
Assert ($result.Output -contains 'success') 'CaptureOutput lost stdout'
$result = Invoke-WslProcess -Arguments @('other-error') -Quiet
Assert ($result.ExitCode -eq 42) 'Quiet native failure was not preserved'
Assert ($result.Output.Count -eq 0) 'Quiet mode retained output'
# Exercise the streaming Write-Host branch, also used by the wizard.
$result = Invoke-WslProcess -Arguments @('other-error') -LogPath (Join-Path $TestDirectory 'stream.log')
Assert ($result.ExitCode -eq 42) 'Streaming failure exit code changed'
Write-Host 'PASS WSL native logging: stderr, exit 127/42/0, full log, bounded tail, redaction, spaces, quiet and streamed output.'
