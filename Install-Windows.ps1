[CmdletBinding()]
param([string]$TargetWindowsDirectory="",[switch]$RepairNow)
$ErrorActionPreference="Stop"
function Resolve-AIMOSTarget([string]$Path){
  if([string]::IsNullOrWhiteSpace($Path)){$Current=(Get-Location).Path;if(Test-Path -LiteralPath (Join-Path $Current "Vagrantfile") -PathType Leaf){Write-Host "Using current Vagrant working directory: $Current" -ForegroundColor Cyan;return $Current};throw "TargetWindowsDirectory was not supplied and the current directory has no Vagrantfile. cd to the existing AIM OS Windows VM project or pass -TargetWindowsDirectory."}
  if(-not(Test-Path -LiteralPath $Path -PathType Container)){throw "AIM OS Windows VM target directory does not exist: $Path"};$Resolved=(Resolve-Path -LiteralPath $Path).Path;if(-not(Test-Path -LiteralPath (Join-Path $Resolved "Vagrantfile") -PathType Leaf)){throw "The selected directory is not an AIM OS Vagrant project: $Resolved"};return $Resolved
}
$TargetWindowsDirectory=Resolve-AIMOSTarget $TargetWindowsDirectory
$Installer=Join-Path $PSScriptRoot "installers\windows-vm\Install-AIMOS-0.8-WindowsVM.ps1";if(-not(Test-Path $Installer)){throw "Universal Windows installer missing: $Installer"}
Write-Host "AIM OS 0.8.1 Commercial Symbiotic Fabric - Windows bootstrap" -ForegroundColor Cyan
Write-Host "Target project: $TargetWindowsDirectory"
if($RepairNow){& $Installer -TargetWindowsDirectory $TargetWindowsDirectory -RepairNow}else{& $Installer -TargetWindowsDirectory $TargetWindowsDirectory}
